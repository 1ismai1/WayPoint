# Design Specification: Local Zero-Cost AI Job Auto-Applier & Career Ops System

**Date:** 2026-12-06  
**Status:** Ready for User Approval  
**Target Workspace:** `c:\AI Auto Applier`

---

## 1. Intent & Why

Build a **100% locally hosted, \$0-API-cost job discovery, evaluation, and hybrid browser auto-fill web application** tailored specifically to securing **4-month or 8-month Embedded, Firmware, Silicon Validation, and Hardware/PCB Design co-op / internship roles** (prioritizing Summer 2027 May–Aug and open to Winter/Spring 2027 Jan–May).

Beyond solving the daily friction of scanning boards, filtering out ineligible 12/16-month terms and defense contractors, and filling repetitive ATS forms (especially Workday, Greenhouse, Lever, Ashby, AMD iCIMS, and Tesla), this project is built to serve as a **flagship engineering portfolio piece** with a clean custom UI, built-in sanitized **Demo Mode**, and a post-build `ARCHITECTURE.md` interview guide.

---

## 2. Goals, Non-Goals & Anti-Goals

### Goals
- **\$0 cloud inference cost:** All job scoring, term-length extraction, screening Q&A drafting, and Tier 2 browser actions run locally on the user's GPU via Ollama.
- **High-signal Embedded/Firmware filtering:** Strictly enforce 4/8-month term filtering and defense-contractor exclusions before human review.
- **Reuse proven open-source career primitives (`career-ops`):** Leverage `career-ops-hq/career-ops` for portal scanning (`portals.yml` / `scan.mjs`), the structured A–H evaluation rubric, `profile.yml`/`cv.md` contracts, Playwright PDF generation (`generate-pdf.mjs`), and anti-hallucination verification (`verify-cv-facts.mjs`) — powered by local Ollama instead of paid coding CLIs.
- **Fast, reliable Two-Tier Hybrid Browser Automation:** Deterministic Playwright (`< 3s`, 0 LLM calls) handles 80%+ of fields across **generic multi-tenant Workday (`*.myworkdayjobs.com`)**, Greenhouse, Lever, Ashby, AMD iCIMS, and Tesla; `browser-use` (`qwen3:8b`, `use_vision=False`) handles custom screening questions via a clean CDP handoff.
- **Live vs. AFK human-in-the-loop workflow:** Support unattended AFK pre-staging (avoiding ATS session timeouts) and Live mode with native Windows toast notifications (`winotify`).
- **Portfolio-grade presentation:** Editorial-utilitarian React + Vite + Tailwind UI inspired by `usetempra.com` using the locked 4-color palette (`#3C1642` dominant Deep Plum, `#FFFFFF`/`#F4F8F8` White, `#086375` Deep Ocean Teal, `#1DD3B0` Vibrant Mint), plus a client-side sanitized **Demo Mode** for static portfolio hosting.

### Non-Goals
- Multi-user authentication, cloud SaaS deployment, or hosted browser farms.
- Fine-tuning custom LLMs (e.g., on Google Colab), which risks degrading structured JSON and tool-calling reliability.
- Replacing `career-ops` by forking `wihlarkop/applykit` or installing WeasyPrint/GTK DLLs on Windows.

### Anti-Goals (Hard Failure Conditions Even If Code Runs)
- **Never auto-submit an application:** Clicking final Submit/Apply confirmation buttons must be blocked in code at the `browser-use` controller/DOM layer — never just by prompt instruction.
- **Never attempt to solve or bypass CAPTCHAs, MFA, OTPs, or bot challenges:** Always pause cleanly in `NEEDS_HUMAN_AUTH` and notify the user to act in the visible Chromium window.
- **Never fabricate or alter resume facts:** Default to verified static single-column PDFs with intact clickable links; block any on-demand tailored PDF that fails `verify-cv-facts.mjs`.
- **Never hold GPU VRAM idle during gaming/other tasks:** Respect `OLLAMA_KEEP_ALIVE=5m` and avoid thrashing VRAM between scoring and browser runs.
- **Never expose private job history or personal credentials in Demo Mode.**

---

## 3. Target Environment & Constraints

- **Host OS:** Windows 11 Desktop
- **Hardware:** NVIDIA GeForce RTX 5060 Ti (16 GB VRAM), AMD Ryzen 5 9600X, 32 GB DDR5 RAM
- **Installed Runtimes (Verified):**
  - **Node.js `v24.14.1`:** Satisfies `career-ops` (`>= 22.13`).
  - **Ollama:** Must be **`v0.40.21` or newer** for `qwen4_moe` / engram table support (`OLLAMA_KEEP_ALIVE=5m` configured in environment).
  - **Python:** System global Python is `3.14.4`; to guarantee wheel compatibility for `browser-use==1.0.9`, `playwright`, `apscheduler`, `python-jobspy`, and `winotify`, the backend **must use `uv` pinned to Python 3.12** (`uv python install 3.12`, `.python-version` = `3.12`).
  - **No Docker / No WeasyPrint:** Run natively on Windows (`localhost:3000` Vite dev/preview, `localhost:8000` FastAPI, `localhost:11434` Ollama).

---

## 4. Approaches Considered & Selected Architecture

| Approach | Summary | Trade-offs | Decision |
| :--- | :--- | :--- | :--- |
| **Option A (Chosen): `career-ops` Core + Thin FastAPI/SQLite-WAL + Custom React/Vite UI** | Use `career-ops` as the career engine (`portals.yml`, `scan.mjs`, A–H rubric, `generate-pdf.mjs`, `verify-cv-facts.mjs`); build a lean FastAPI daemon + Two-Tier CDP runner + bespoke portfolio UI. | Cleanest separation of concerns, zero upstream UI merge conflicts, no WeasyPrint on Windows, full portfolio ownership. Slightly more initial UI work than reusing a prebuilt dashboard. | **Selected** |
| **Option B: Extend `career-ops/web/` Next.js UI + Python Service** | Keep `career-ops`'s Next.js UI and bolt on an Autopilot drawer calling a Python service. | Faster initial CRUD, but creates merge friction with upstream `career-ops` and forces two JS/TS build surfaces. | Rejected |
| **Option C (`PLAN.md` original): Fork `wihlarkop/applykit` + Optional `career-ops` Script** | Fork ApplyKit (SvelteKit + FastAPI + WeasyPrint) and graft daemon/CDP logic onto it. | Duplicates `career-ops` rubric/tracker/PDF, requires WeasyPrint GTK DLLs on Windows, and produces a bolted-on UI. | Rejected |

---

## 5. Candidate Profile, Compliance Auto-Fill, Self-Learning Memory & Gatekeeper

Pre-seeded in `career-ops` (`profile.yml`, `cv.md`) and backed by a **gitignored local profile (`backend/app/data/profile.local.json`)** plus an in-app **Profile & Memory Drawer** for Tier 1/Tier 2 filling:

- **Role Targets:** Firmware Engineering, Embedded Systems, Silicon/Post-Silicon Validation, Hardware/PCB Design Co-op / Internships.
- **Target Companies:** AMD, NVIDIA, Tesla, Intel, Qualcomm, Apple, Rivian, Celestica, Synopsys, QNX/BlackBerry (plus commercial semiconductor/robotics/hardware firms).
- **Location Priority:** Waterloo, Hamilton, Greater Toronto Area (GTA), Ottawa, Greater Vancouver / BC, and US big-tech hubs for J-1 eligible internships.
- **Core Technical Stack:** Bare-metal C/C++ (register-level, no HAL), STM32 (Cortex-M4), FreeRTOS, DMA, FatFS, I2C/SPI/UART/ADC, ESP32, Verilog/FPGA (Quartus, DE10), Altium Designer, KiCad, OTA Bootloaders, Go, Python, Logic Analyzers.
- **Flagship Artifacts:**
  1. Secure Dual-A/B OTA Firmware Bootloader for STM32 (VTOR relocation, CRC32, Go chunked signing server, Python fault-injection tests).
  2. Bare-Metal STM32 IMU Data Logger + Custom Altium PCB Shield (FreeRTOS, DMA, FatFS, SD power-cycling recovery, `< 0.06%` clock drift calibration).
- **Links:** GitHub `https://github.com/alex-example` | Portfolio `https://alex-example.dev`.
- **PII & High-Stakes Compliance Auto-Fill (`profile.local.json`):** Stores legal name, email, phone, address, university, degree, graduation date, GPA, citizenship(s), work authorization, J-1/co-op eligibility, sponsorship requirements, gender, ethnicity, and voluntary EEO/self-identification answers so Tier 1 and Tier 2 **automatically fill compliance & EEO fields on the user's behalf**.
- **Self-Learning Intervention Memory (`learned_answers` table in SQLite):** Whenever an unseen compliance, demographic, or screening question requires human intervention (whether edited in the Review Queue UI or typed/selected directly by the user inside the visible Chromium tab before clicking **Mark as Submitted**), a lightweight Playwright DOM readback captures the newly answered field before closing the tab and stores `(question_text, normalized_key, field_type, answer, ats_scope)` in `learned_answers`. Subsequent Tier 1 (exact/fuzzy label match) and Tier 2 (injected learned memory) runs automatically recall and fill that answer. The user can inspect, edit, or delete memorized answers in `[03] Scout & Rules` (or the Profile & Memory drawer).

### Two-Stage Dealbreaker Filter (`backend/app/services/gatekeeper.py`)
1. **Stage 1 — Deterministic Blocklist & Rule Pre-Filter (0 LLM tokens):**
   - Reject immediately if company matches defense/military-industrial blocklist (`L3Harris`, `Lockheed Martin`, `Raytheon`, `RTX`, `Northrop Grumman`, `General Dynamics`, `BAE Systems`, `Anduril`, `Palantir`, plus configurable keywords).
   - Reject immediately if job title/metadata explicitly states `12-month` or `16-month` co-op.
2. **Stage 2 — Structured LLM Extraction (via Qwen4):**
   - Outputs strict JSON schema including `term_months: 4 | 8 | 12 | 16 | unknown`, `defense_contractor: bool`, `clearance_or_citizenship_required: bool`, `fit_score: 0..100`, `career_ops_tier: 1..5`, `rubric_breakdown`, `matched_keywords`, `missing_keywords`, and `drafted_answers`.
   - `12` or `16` months or `clearance_or_citizenship_required == true` $\rightarrow$ `REJECTED` (reason persisted; `[Designer Call]` auto-rejecting explicit security-clearance / citizenship-locked JDs prevents wasted queue noise).
   - `4` or `8` months $\rightarrow$ eligible for `READY_FOR_REVIEW` if `fit_score >= 70`.
   - `unknown` term length (common when JDs omit duration) or `fit_score < 70` (non-rejected) $\rightarrow$ **remains in `SCOUTED`** with a `TERM_UNKNOWN` / `LOW_FIT` badge for manual triage in the UI (`Promote to Review` or `Reject`) instead of entering `READY_FOR_REVIEW` or auto-launching in Live Mode `[Designer Call]`.

---

## 6. System Architecture & Component Contracts

```text
+-------------------------------------------------------------------------+
|        CUSTOM PORTFOLIO FRONTEND (React + Vite + Tailwind, :3000)       |
|  - Deep Plum (#3C1642) + White (#FFFFFF) + Teal (#086375) + Mint (#1DD3B0)|
|  - [01] Review Queue (Quick Link Composer + Master-Detail + CDP Stage)  |
|  - [02] Pipeline Kanban  |  [03] Scout & Rules  |  Built-in Demo Mode   |
+------------------------------------+------------------------------------+
                                     | REST + SSE (localhost:8000)
+------------------------------------v------------------------------------+
|           FASTAPI BACKEND & AUTOPILOT DAEMON (Python 3.12 via uv)       |
|  - SQLite (WAL + busy_timeout=5000), URL canonicalizer & deduplication  |
|  - career-ops Bridge (Node v24 subprocesses: scan.mjs, generate-pdf.mjs,|
|    verify-cv-facts.mjs; reads profile.yml / cv.md / portals.yml)        |
|  - Pure Ollama Client (localhost:11434, 5m TTL, batched Qwen4 -> 8B)    |
|  - APScheduler Scout (45m ±10m jitter) + Live/AFK Queue + winotify      |
+--------------------+-----------------------------------+----------------+
                     | CDP over localhost:9222           |
        +------------v------------+         +------------v------------+
        | TIER 1: DETERMINISTIC   |         | TIER 2: AGENTIC         |
        | PLAYWRIGHT FAST-FILLER  |-------->| BROWSER-USE (v1.0.9)    |
        | (< 3 sec, 0 LLM calls)  | Clean   | (qwen3:8b, temp=0.0,    |
        | - Workday (*.myworkday  | CDP     |  use_vision=False,      |
        |   jobs.com multi-tenant)| handoff |  max_actions_per_step=5)|
        | - Greenhouse/Lever/Ashby|         | - Code Submit Blocker   |
        | - AMD iCIMS / Tesla     |         | - NEEDS_HUMAN_AUTH Pause|
        +-------------------------+         +-------------------------+
```

### 6.1 `career-ops` Integration Layer (`./career-ops` + `backend/app/services/career_ops_bridge.py`)
- Clone `https://github.com/career-ops-hq/career-ops.git` into `./career-ops` (excluded from git commits or pinned as a clean submodule so upstream updates stay intact).
- Configure `career-ops/config/profile.yml`, `career-ops/cv.md`, and `career-ops/portals.yml` (including NVIDIA, AMD, Rivian, Tesla, Synopsys, Celestica, Intel, Qualcomm, Apple, QNX).
- **Discovery:** Backend runs `node career-ops/scan.mjs` via subprocess, parses newly discovered postings, and merges them with direct Greenhouse/Lever/Ashby JSON polling and optional `JobSpy` queries.
- **Rubric Evaluation (Local Ollama Replacement):** Rather than shelling out to Claude Code CLI, our backend reads `career-ops`'s A–H evaluation rubric prompt template and runs it locally against Ollama (`Qwen4-35B-A3B`).
- **On-Demand Tailored PDF + Verification:** When the user clicks **Generate Tailored PDF** for a priority role, `Qwen4` first produces a constrained Markdown/JSON reorder-and-emphasis patch over existing `cv.md` bullets/summary (never inventing employers, dates, or metrics). The backend then invokes `node career-ops/generate-pdf.mjs` (Playwright HTML-to-PDF) followed by `node career-ops/verify-cv-facts.mjs`. If verification exits non-zero or flags any unverified metric/date, attachment is blocked, the UI surfaces the flagged diff, and the system automatically falls back to the verified static base PDF `[Designer Call]`.
- **Ledger Sync:** SQLite is the single runtime source of truth; submitting, skipping, or receiving an interview performs a **one-way export** to `career-ops/applications.md` so manual CLI edits never conflict with daemon state `[Designer Call]`.

### 6.2 Pure Ollama Inference & VRAM Discipline (`backend/app/services/llm_client.py`)
- **Runtime:** Pure Ollama at `http://localhost:11434/v1` (`OLLAMA_KEEP_ALIVE=5m`).
- **Models (Configurable via `.env`):**
  - `OLLAMA_REASONING_MODEL=hf.co/unsloth/Qwen4-35B-A3B-GGUF:UD-Q3_K_XL` (user may swap to `:UD-IQ4_XS` or `qwen4:35b-a3b`). Context length capped at `12288–16384` (`num_ctx`) to stay comfortably within 16 GB VRAM.
  - `OLLAMA_AGENT_MODEL=qwen3:8b` (`temperature=0.0`) for Tier 2 DOM actions.
- **Batching & Answer-Bank Strategy to Avoid VRAM Thrashing `[Designer Call]`:** The Autopilot worker completes an entire scout/scoring/Q&A-drafting batch using `Qwen4-35B-A3B` **before** dispatching Tier 2 `qwen3:8b` browser sessions, preventing repeated 10+ GB model swaps on every single job. Because portals like Workday/iCIMS/Tesla only reveal some `Application Questions` after opening the Apply wizard, `Qwen4` also maintains a pre-drafted **Reusable Answer Bank** in `master_profile.json` (covering common firmware debugging, hardware bring-up, OTA/RTOS, and co-op availability prompts) so `qwen3:8b` answers unseen runtime fields rapidly with zero VRAM swap.

### 6.3 Database, State Machine & Daemon (`backend/app/`)
- **SQLite Configuration:** Enable `PRAGMA journal_mode=WAL;` and `PRAGMA busy_timeout=5000;` on every connection so concurrent FastAPI HTTP reads and APScheduler writes never raise `database is locked`.
- **Job Lifecycle State Machine:**
  - `SCOUTED` $\rightarrow$ `REJECTED` (dealbreaker) or `READY_FOR_REVIEW` (fit $\ge 70$, or `< 70` manually staged via Quick Link Composer / promoted from `SCOUTED`)
  - `READY_FOR_REVIEW` $\rightarrow$ `FILLING` (Tier 1/2 running)
  - `FILLING` $\rightarrow$ `NEEDS_HUMAN_AUTH` (email OTP / MFA / CAPTCHA detected) | `AWAITING_SUBMIT` (filled, hard guardrail paused) | `READY_FOR_REVIEW` (on user abort/retry)
  - `NEEDS_HUMAN_AUTH` $\rightarrow$ `FILLING` (when user clicks **Resume After Sign-In**)
  - `AWAITING_SUBMIT` $\rightarrow$ `SUBMITTED` (triggers Playwright DOM readback to capture any user-edited answers into `learned_answers`) | `SKIPPED`
  - `SUBMITTED` $\rightarrow$ `INTERVIEW`
- **APScheduler Scout:** Runs every `45 minutes` with `±10 minute` jitter (`misfire_grace_time=300`). By default `[Designer Call]`, the 45-minute loop runs `career-ops/scan.mjs` plus direct Greenhouse/Lever/Ashby/Workday endpoints; **`JobSpy` (LinkedIn/Indeed/Glassdoor) is opt-in/toggleable** in `[03] Scout & Rules` (scoped to Ontario/BC queries + target-company US J-1 hubs) to minimize IP rate-limiting and login-walled redirects. Every discovered URL is **HTTP-redirect unwrapped** (`HEAD`/`GET` with timeout, plus Playwright-assisted fallback when needed) and stripped of tracking query params (`utm_*`, `ref`, `gh_src`) before deduplication in `seen_jobs` and ATS classification.
- **Live vs. AFK Execution Modes:**
  - **AFK Mode:** Daemon only discovers, scores, and stages jobs into `READY_FOR_REVIEW` (no browser tabs opened, preventing Workday/iCIMS 15–30 min session timeouts). Clicking **Start Review Session** steps through queued jobs sequentially.
  - **Live Mode:** When idle (no active `FILLING` or `AWAITING_SUBMIT` lock), automatically picks the next `READY_FOR_REVIEW` job, runs Tier 1 + Tier 2, fires a Windows toast (`winotify`: e.g., *"NVIDIA Firmware Intern ready for review"*), and waits until the user clicks **Mark as Submitted** or **Skip** before advancing.
- **REST & SSE API Surface:**
  - `GET /api/jobs`, `POST /api/jobs/stage-url` (Quick Link Composer), `PATCH /api/jobs/{id}` (edit drafted Q&A, update Kanban status, promote `SCOUTED` $\rightarrow$ `READY_FOR_REVIEW`, select PDF)
  - `POST /api/jobs/{id}/generate-pdf` (runs `career-ops` PDF + fact check)
  - `POST /api/auto-apply/{id}`, `POST /api/auto-apply/{id}/resume`, `POST /api/auto-apply/{id}/mark-submitted` (captures DOM intervention answers into `learned_answers` before advancing)
  - `GET /api/profile`, `PUT /api/profile`, `GET/POST/DELETE /api/learned-answers` (manage compliance defaults & memorized answers)
  - `GET /api/auto-apply/events` (SSE stream emitting live Tier 1 / CDP / Tier 2 / Guardrail steps)
  - `GET /api/daemon/status`, `POST /api/daemon/toggle` (`autopilot`, `live_mode`), `POST /api/daemon/scan-now`

### 6.4 Two-Tier Hybrid Browser Automation (`backend/app/services/auto_apply/`)
1. **Managed Chromium Lifecycle (`browser_manager.py`):**
   - Launches local Playwright Chromium once as a managed subprocess with `--remote-debugging-port=9222`, `--user-data-dir=./browser_profile`, and visible window (`headless=False`) so Workday/iCIMS/Tesla sessions persist across runs.
   - Ensures single-job execution lock (`asyncio.Lock`) so two jobs never mutate the active tab simultaneously.
2. **ATS Detector (`ats_detector.py`):**
   - Unwraps aggregator redirects (LinkedIn/Indeed) first, then classifies host/path into:
     - `workday`: `*.myworkdayjobs.com` (generic multi-tenant — covers NVIDIA, Rivian, Synopsys, Celestica, Intel, Qualcomm, QNX/BlackBerry)
     - `greenhouse`: `boards.greenhouse.io` or `job-boards.greenhouse.io`
     - `lever`: `jobs.lever.co`
     - `ashby`: `jobs.ashbyhq.com`
     - `amd_icims`: `careers.amd.com` or `*.icims.com`
     - `tesla_custom`: `tesla.com/careers`
     - `generic`: all other portals (routes straight to Tier 2)
3. **Tier 1 — Deterministic Playwright Fast-Filler (`tier1_playwright.py`):**
   - Connects via `playwright.async_api` `chromium.connect_over_cdp("http://localhost:9222")` and opens/reuses a tab.
   - **Automatic ATS Sign-In & Auth/Bot Gate Policy:** User ATS credentials (default email/password plus optional per-tenant overrides for Workday/iCIMS/Tesla) are stored securely in **Windows Credential Manager (`keyring`)** (with optional gitignored `.env` fallback). When Tier 1 encounters a standard Sign-In or Workday Create-Account screen, it **automatically signs in** using those stored credentials. It **ONLY pauses cleanly in `NEEDS_HUMAN_AUTH`** (and fires a Windows toast) when an **Email OTP / MFA code** or **CAPTCHA / anti-bot challenge** appears.
   - **Generic Multi-Tenant Workday Handler (`workday`):** Drives standard `data-automation-id` controls (`legalNameSection_firstName`, `legalNameSection_lastName`, `addressSection_*`, `phone-number`, `file-upload-input-ref`, `bottom-navigation-next-button`) across `My Information` $\rightarrow$ `My Experience` $\rightarrow$ `Application Questions` $\rightarrow$ `Voluntary Disclosures` (auto-filling saved compliance/EEO defaults and `learned_answers`) $\rightarrow$ `Review`. Captures remaining unanswered tenant-specific screening questions into a structured `remaining_fields` list.
   - **Greenhouse / Lever / Ashby / AMD iCIMS (`#icims_content_iframe`) / Tesla:** Maps deterministic selectors, auto-fills matching compliance/learned fields, and uploads the verified PDF (`input[type="file"]`).
   - **Clean Handoff:** Closes only the Playwright CDP client connection (`browser.close()` on a `connect_over_cdp` handle disconnects Playwright **without** terminating the Chromium process) before Tier 2 runs.
4. **Tier 2 — `browser-use` Agentic Fallback (`tier2_browser_use.py`):**
   - Skipped completely (0 LLM calls!) if Tier 1 reports `0` remaining required fields and reaches the final review step.
   - Otherwise attaches `browser-use==1.0.9` via `Browser(config=BrowserConfig(cdp_url="http://localhost:9222"))` with `ChatOpenAI(model=OLLAMA_AGENT_MODEL, base_url="http://localhost:11434/v1", api_key="ollama", temperature=0.0)`, `use_vision=False`, `max_actions_per_step=5`.
   - Context contains **only** lean `profile.local.json` (excluding login passwords — passwords stay isolated in Tier 1 `keyring`), `learned_answers` matches, and pre-drafted Q&A for that job.
5. **Code-Level Hard Submit Guardrail:**
   - Implemented inside the `browser-use` action layer (custom controller filter / pre-click DOM inspection) **and** in Tier 1 Workday navigation: any button or link whose accessible name, `value`, `aria-label`, or `data-automation-id` matches `submit`, `apply now`, `send application`, `confirm submission`, or `bottom-navigation-next-button` on the final `Review` step is **hard-blocked**, raising a handled `SubmitGuardrailTriggered` event that transitions the job to `AWAITING_SUBMIT`.

### 6.5 Resume Attachment & Tailoring Strategy
- **Default Safe Path:** Start with **one main verified single-column resume PDF** in `./resumes/` (selected as the default attachment), while supporting additional role-track PDFs as the user adds them over time — guaranteeing zero layout breakage and intact clickable GitHub/Portfolio links.
- **Optional Tailored Path:** Clicking **Generate Tailored PDF** runs `career-ops` `generate-pdf.mjs` + `verify-cv-facts.mjs` and attaches the generated file only after fact-check passes.

### 6.6 Portfolio Frontend (`frontend/`, React + Vite + Tailwind)
- **Visual System (Locked in [ui-mockup-v3.html](file:///C:/Users/ismai/.gemini/antigravity/brain/d7478fa5-177e-447a-adf3-10b4ffb4f3fb/ui-mockup-v3.html)):**
  - **4-Color Palette:** Dominant Deep Plum (`#3C1642` textured sidebar, top header bar, primary composer/stage headers, selected queue rows, primary CTAs), Pure White (`#FFFFFF`) & Cool Porcelain (`#F4F8F8`) surfaces with `1px #DCE6E8` hairlines, Deep Ocean Teal (`#086375`) active nav & GPU card, Vibrant Mint (`#1DD3B0`) micro-eyebrows, live status dots, progress bars, and guardrail tags. Zero `#AFFC41` or `#B2FF9E`.
  - **Typography Contrast Rule:** All primary titles and `Company — Role` headings on Deep Plum (`#3C1642`) render **100% pure white (`#FFFFFF`)** — never split-colored with Vibrant Mint.
  - **Editorial-Utilitarian Craft (`usetempra.com` inspired):** Bracketed monospace eyebrows (`[01]`, `[02]`, `[03]`, `[→]`), tightly-tracked headings, subtle SVG noise-grain on dark plum/teal surfaces, restrained corner radii (`4px–10px`), crisp architectural dividers.
- **Views:**
  1. `[01] Review Queue`: Quick Link Composer + Master-Detail queue + fit/rubric breakdown + PDF/Q&A editor + Split Live CDP Stage (`01 Tier 1` / `02 CDP -> browser-use` / `03 Guardrail Review` + mock/live trace & `NEEDS_HUMAN_AUTH` resume).
  2. `[02] Pipeline Kanban`: 5-column pipeline (`Scouted`, `Ready for Review`, `Auth Needed`, `Submitted`, `Interview`) synced with backend/SQLite.
  3. `[03] Scout & Rules`: 3×3 ATS Portal Grid + Ollama routing status + Dealbreaker Gatekeeper & rejected audit list.
- **Portfolio Demo Mode:** Built-in `DEMO_MODE` toggle (also auto-enabled when no local backend is reachable on static deployment like Vercel) powered by a sanitized embedded dataset of Embedded/Firmware sample roles and a deterministic animated CDP trace replay.

---

## 7. Post-Build `ARCHITECTURE.md` & Verification Criteria

After implementation and testing pass, generate `./ARCHITECTURE.md` covering:
1. 1-page system overview & data flow mapped to exact file paths.
2. Key engineering trade-offs (Tier 1 vs. Tier 2 latency/cost, Pure Ollama 16 GB VRAM batching & 5m keep-alive, `career-ops` integration vs. fine-tuning, AFK vs. Live session timeout handling).
3. Two real **Problem $\rightarrow$ Root Cause $\rightarrow$ Fix** bug stories encountered during the build/verification.
4. 5-question interview cheat sheet with concise, owner-level answers and measured timings.

### Verification Criteria (Must All Pass Before Completion)
- **Zero Cloud Calls:** Scoring, Q&A drafting, and Tier 2 browser actions work with external internet disabled for LLM endpoints (`localhost:11434` only).
- **Tier 1 Speed & Workday/ATS Routing:** Deterministic Playwright fill + PDF upload completes in `< 3s` on Greenhouse/Lever and navigates multi-step generic Workday (`*.myworkdayjobs.com`), AMD iCIMS, and Tesla forms into Tier 2 or `NEEDS_HUMAN_AUTH`.
- **Hard Submit Blocker:** Automated test verifies Tier 1 and Tier 2 (`browser-use`) refuse to click Submit buttons and halt in `AWAITING_SUBMIT`.
- **Dealbreaker Gatekeeper:** 12/16-month terms and defense contractors auto-reject; `unknown` terms flag `TERM_UNKNOWN`.
- **Daemon & VRAM Lifecycle:** Autopilot deduplicates unwrapped URLs, respects SQLite WAL under concurrent requests, fires `winotify` toast in Live Mode, and unloads Ollama VRAM after 5m idle.
- **Frontend & Demo Mode:** All 3 views render cleanly in live mode and static Demo Mode (without backend running).

---

## 8. Decision Attribution (User Decisions vs. Designer Calls vs. Builder Scope)

- **User Decisions:**
  - Option A (`career-ops` core + custom web app), generic multi-tenant Workday (`*.myworkdayjobs.com`) first-class support, Pure Ollama GPU setup (`Qwen4-35B-A3B` + `qwen3:8b`, `5m` keep-alive), `usetempra.com`-inspired layout & locked 4-color palette (`#3C1642` dominant, `#FFFFFF`, `#086375`, `#1DD3B0`; zero `#AFFC41`; pure white `Company — Role` headings on plum), built-in Portfolio Demo Mode.
  - Fit score staging threshold: **`>= 70`** (non-rejected jobs `< 70` stay in `SCOUTED`).
  - Resume & compliance strategy: start with **one main single-column PDF** (extensible as new versions are added), auto-fill saved PII/citizenship/work-auth/EEO disclosures from local config, and **memorize any new human-answered interventions** (`learned_answers`) for automatic reuse on future applications.
  - Automatic ATS sign-in using user-supplied credentials, pausing in `NEEDS_HUMAN_AUTH` **only** for OTPs/MFA or CAPTCHAs.
- **Designer Calls (Settled Here — Flag If You Disagree):**
  - Store ATS login credentials in **Windows Credential Manager (`keyring`)** (with optional gitignored `.env` fallback), keeping passwords strictly out of Tier 2 LLM prompts.
  - Capture manual browser interventions via Playwright DOM readback on `Mark as Submitted` into SQLite `learned_answers` (plus an in-app Profile & Memory editor).
  - Use `uv` with Python 3.12 instead of system Python 3.14.4.
  - Use React + Vite + Tailwind for `frontend/` rather than SvelteKit/ApplyKit.
  - Enable SQLite `WAL` mode + `busy_timeout=5000`; unwrap aggregator redirects (with Playwright fallback) before ATS detection.
  - Launch Chromium once via `--remote-debugging-port=9222` and disconnect Playwright's CDP handle cleanly before attaching `browser-use==1.0.9`.
  - Enforce the Submit blocker in code at the controller/DOM layer, and introduce `NEEDS_HUMAN_AUTH` + `TERM_UNKNOWN` explicit states.
  - Keep `TERM_UNKNOWN` and `< 70` fit jobs in `SCOUTED` (manual promotion required before Live Mode), and auto-reject explicit security-clearance / citizenship-locked roles in Stage 2.
  - Default to static verified single-column PDFs; for on-demand tailoring, `Qwen4` produces a reorder/emphasis patch over `cv.md`, runs `generate-pdf.mjs` + `verify-cv-facts.mjs`, and falls back to the static PDF on any failure. Sync `applications.md` one-way from SQLite.
  - Batch Qwen4 scoring/drafting passes (including a reusable Answer Bank for unseen ATS questions) before `qwen3:8b` browser passes to prevent 16 GB VRAM thrashing.
  - Keep `career-ops/scan.mjs` + direct ATS feeds on by default every 45m, and make `JobSpy` opt-in/toggleable in `[03] Scout & Rules`.
- **Left to the Builder:** Exact SQLAlchemy table schemas/Alembic migrations, FastAPI router module layout, Playwright selector heuristics & retry backoffs per ATS, React component hierarchy, and unit/integration test fixtures.
