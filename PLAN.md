# Master Build Specification: Local Zero-Cost AI Job Auto-Applier & Career Ops System

> **Target Executor:** Google Antigravity (Orchestrator + Execution Agents)  
> **Project Goal:** Build a 100% locally hosted, $0-API-cost AI web application that continuously discovers jobs, evaluates resume-to-JD fit, tailors application materials, and automatically fills out job applications (Greenhouse, Lever, Ashby, **AMD iCIMS**, **NVIDIA Workday**, **Tesla Custom Portal**) using a **Two-Tier Hybrid Browser Automation** engine—pausing before final submission for human verification.

---

## 1. System Philosophy & Architectural Decisions

### 1.1 Product Inspiration & Reference Benchmarks
This system combines the UX simplicity of commercial AI appliers with the privacy, speed, and zero-cost economics of open-source local tooling:
* **Primary UX Reference — `usetempra.com`:**
  * *Core loop:* Paste a job URL $\rightarrow$ Scrape & score fit $\rightarrow$ Auto-fill application fields $\rightarrow$ Pause on review screen $\rightarrow$ Track status.
  * *What we replicate:* One-click link-to-apply workflow, pre-submit human-in-the-loop review mode, and centralized application tracking.
  * *What we improve:* Zero monthly subscription ($0 vs. $10–$35/mo), 100% local GPU inference, deterministic fast-path scripting, continuous autonomous job scouting, and deep technical profile matching.
* **Open-Source Foundation & Reference Templates:**
  1. **`wihlarkop/applykit`** (`https://github.com/wihlarkop/applykit`) — **Primary Web App Base.** Self-hosted SvelteKit 2 (Svelte 5 runes + Tailwind CSS v4) + FastAPI (Python 3.12, SQLAlchemy, Alembic) + SQLite + WeasyPrint + LiteLLM (Ollama-ready). Provides CV/Cover Letter generation, Fit Analysis, Smart Apply, and Kanban tracking out of the box.
  2. **`career-ops-hq/career-ops`** (`https://github.com/career-ops-hq/career-ops`) — **Discovery & Batch Scoring Reference.** Open-source local job search agent that scans career boards, scores listings 1–5 against a master profile, and enforces a fit threshold.
  3. **`speedyapply/JobSpy`** (`https://github.com/speedyapply/JobSpy`) — **Autonomous Aggregator Scraper.** Scrapes LinkedIn, Indeed, Glassdoor, and ZipRecruiter on a scheduled interval.
  4. **`browser-use/browser-use`** (`https://github.com/browser-use/browser-use`) — **Tier 2 Agentic Browser Engine.** MIT-licensed Python library (`browser-use>=1.0.11`) that controls local Chromium via raw Chrome DevTools Protocol (CDP) using DOM-first text extraction.

### 1.2 Why Local Web App (`localhost`) Instead of Cloud Vercel
* **Constraint:** A cloud-hosted Vercel frontend cannot directly reach a local GPU (`localhost:11434`) or spawn a visible local Chromium window without exposing the home network via reverse tunnels.
* **Solution:** Run the full web application locally on **`http://localhost:3000`** (Frontend) and **`http://localhost:8000`** (FastAPI Backend), talking directly to **`http://localhost:11434`** (Ollama) and local Chromium.

### 1.3 Why RAG + Structured Profile Instead of Fine-Tuning / Google Colab
* **Do NOT fine-tune a custom model on Google Colab.** Fine-tuning risks *catastrophic forgetting* (degrading structured JSON output and browser-automation tool calling).
* **Use Local Inference + RAG + Structured JSON Context:**
  * **Target Hardware:** Desktop PC with **NVIDIA RTX 5060 Ti (16 GB VRAM)**, AMD Ryzen 5 9600X, 32 GB DDR5 RAM.
  * **Inference Engine:** **Ollama** or **llama-server** (OpenAI-compatible API at `http://localhost:11434/v1`).
  * **Model Routing & VRAM Safety Strategy:**
    * *Heavy Reasoning / Fit Scoring / Tailoring:* **`unsloth/Qwen4-35B-A3B-GGUF:UD-IQ4_XS`** (4-bit dynamic quant, ~95.2% benchmark accuracy) with `--moe-cache-mib` + MTP drafting, pinning hot experts in 16 GB VRAM and spilling cold experts cleanly into 32 GB DDR5 RAM. *(Fallback if pure-VRAM fit is ever needed: `UD-Q3_K_XL`.)*
    * *Fast Form-Filling / Browser Agent Actions:* `qwen3:8b` (temperature `0.0` for deterministic JSON actions and low-latency DOM parsing).
    * *Idle Unloading:* Configure `OLLAMA_KEEP_ALIVE=5m` so VRAM is automatically freed between daemon cycles (allowing gaming/other workloads without manual intervention).

---

## 2. Target User Profile & Domain Rules (Embedded / Firmware Co-op)

Antigravity must pre-configure the master profile schema (`profile.json`) and fit-scoring rubric for the following candidate profile:
* **Role Targets:** Firmware Engineering, Embedded Systems, Silicon/Post-Silicon Validation, Hardware/PCB Design Co-op / Internships.
* **Target Company Tier:** Big Tech, Semiconductor, Automotive/Robotics, and Commercial Hardware companies (e.g., **AMD, NVIDIA, Tesla**, Intel, Qualcomm, Apple, Rivian, Celestica, Synopsys, QNX/BlackBerry).
* **Hard Exclusion Filter (No Defense Contractors):** Automatically reject/flag defense and military-industrial contractors (e.g., L3Harris, Lockheed Martin, Raytheon/RTX, Northrop Grumman, General Dynamics, BAE Systems, Anduril, Palantir).
* **Term Length Filter (Strict):** **4-month or 8-month terms ONLY** (prioritizing Summer 2027 May–Aug, and open to Winter/Spring 2027 Jan–May). **Auto-reject / flag 12-month or 16-month co-ops.**
* **Location Priority:** Waterloo, Hamilton, Greater Toronto Area (GTA), Ottawa, and Greater Vancouver / BC (plus US big-tech hubs for eligible J-1 internships like AMD/NVIDIA/Tesla).
* **Core Technical Stack:** Bare-metal C/C++ (register-level, no HAL), STM32 (Cortex-M4), FreeRTOS, DMA, FatFS, I2C/SPI/UART/ADC, ESP32, Verilog/FPGA (Quartus, DE10), Altium Designer, KiCad, OTA Bootloaders, Go, Python, Logic Analyzers.
* **Flagship Artifacts:**
  * Secure Dual-A/B OTA Firmware Bootloader for STM32 (VTOR relocation, CRC32, Go chunked signing server, Python fault-injection tests).
  * Bare-Metal STM32 IMU Data Logger + Custom Altium PCB Shield (FreeRTOS, DMA, FatFS, SD power-cycling recovery, `<0.06%` clock drift calibration).
* **Links & Attachments Rule:**
  * GitHub: `https://github.com/alex-example`
  * Portfolio: `https://alex-example.dev`
  * **Important:** Resume PDF already embeds clickable GitHub and Portfolio links. Always attach the clean single-column text-layer PDF file to upload fields.

---

## 3. High-Level System Architecture

```text
+-------------------------------------------------------------------------+
|                    LOCAL WEB DASHBOARD (localhost:3000)                 |
|  [ApplyKit Base: SvelteKit 2 + Svelte 5 + Tailwind v4]                  |
|  - [START / STOP AUTOPILOT] Toggle + Live vs. AFK Mode Switch           |
|  - Ready-to-Review Queue ("6 Applications Staged")                      |
|  - Fit Score & Keyword Gap Analyzer (0-100 + 1-5 Rubric)                |
|  - Tailored Resume PDF Preview & Kanban Application Tracker             |
+------------------------------------+------------------------------------+
                                     | REST / WebSockets (localhost:8000)
+------------------------------------v------------------------------------+
|                   FASTAPI BACKEND (Python 3.12 + uv)                    |
|  - SQLite DB (SQLAlchemy + Alembic) with URL Deduplication              |
|  - AUTOPILOT DAEMON (APScheduler): JobSpy + Direct ATS Polling (30-60m) |
|  - Fit Scoring & Auto-Prep Engine (Local Ollama, 5m VRAM Keep-Alive)    |
|  - POST /api/auto-apply (Two-Tier Hybrid Browser Orchestrator)          |
+--------------------+-----------------------------------+----------------+
                     |                                   |
        +------------v------------+         +------------v------------+
        | TIER 1: DETERMINISTIC   |         | TIER 2: AGENTIC         |
        | PLAYWRIGHT FAST-FILLER  |-------->| BROWSER-USE FALLBACK    |
        | (< 2 sec, 0 LLM calls)  | Unfilled| (10-25 sec, Local LLM)  |
        | - Greenhouse/Lever/Ashby| fields  | - use_vision=False      |
        | - AMD (iCIMS)           |         | - max_actions_per_step=5|
        | - NVIDIA (Workday)      |         | - Custom Qs & Edge Cases|
        | - Tesla (Custom Portal) |         |                         |
        +------------+------------+         +------------+------------+
                     |                                   |
                     +-----------------+-----------------+
                                       |
                        +--------------v--------------+
                        | VISIBLE CHROMIUM WINDOW     |
                        | (headless=False) +          |
                        | WINDOWS TOAST NOTIFICATION  |
                        | -> PAUSES BEFORE SUBMIT <-  |
                        | Human verifies & submits -> |
                        | Daemon advances to next job |
                        +-----------------------------+
```

---

## 4. Two-Tier Hybrid Browser Automation Engine (Detailed Spec)

To solve the inherent slowness of pure LLM browser agents, Antigravity must implement a **Two-Tier Orchestrator** inside `backend/app/services/auto_apply/`.

### 4.1 ATS Detector (`ats_detector.py`)
Inspects the incoming job URL and classifies it:
* `greenhouse`: `boards.greenhouse.io` or `job-boards.greenhouse.io`
* `lever`: `jobs.lever.co`
* `ashby`: `jobs.ashbyhq.com`
* `amd_icims`: `careers.amd.com` or `*.icims.com`
* `nvidia_workday`: `nvidia.wd5.myworkdayjobs.com` or `*.myworkdayjobs.com`
* `tesla_custom`: `tesla.com/careers`
* `generic`: All other career portals (routes straight to Tier 2)

### 4.2 Tier 1 — Deterministic Playwright Fast-Filler (`tier1_playwright.py`)
* **Goal:** Fill 80%+ of standard fields in **under 2–4 seconds** with **zero LLM calls**.
* **Implementation:**
  * Launches a persistent **visible** Chromium context (`headless=False`, `user_data_dir="./browser_profile"`) so existing logins for Workday/iCIMS/Tesla stay cached.
  * **Standard Boards (Greenhouse / Lever / Ashby):** Maps predictable CSS selectors (`#first_name`, `#last_name`, `#email`, `#phone`, `input[type="file"]`, GitHub/Portfolio inputs).
  * **AMD (`amd_icims`):** Handles the iCIMS iframe (`#icims_content_iframe`), auto-fills email + privacy consent checkbox, uploads single-column PDF resume, and fills standard contact/education fields.
  * **NVIDIA (`nvidia_workday`):** Uses Workday `data-automation-id` attributes (`legalNameSection_firstName`, `file-upload-input-ref`, `bottom-navigation-next-button`) to navigate the multi-step wizard and upload the resume.
  * **Tesla (`tesla_custom`):** Targets Tesla's proprietary React form inputs (contact info, availability/term dropdowns, resume upload, portfolio/GitHub links).
  * Tracks remaining empty required fields and hands the live CDP session directly to Tier 2.

### 4.3 Tier 2 — `browser-use` Local LLM Fallback (`tier2_browser_use.py`)
* **Goal:** Handle custom screening questions, dynamic React dropdowns, and unexpected portal layouts.
* **Configuration & Speed Optimizations (Mandatory):**
  * **Library:** `browser-use>=1.0.11` connected to local Chromium via CDP (`Browser('chromium')`).
  * **LLM Connection:** Connect to local Ollama using `ChatOpenAI(model="qwen3:8b", base_url="http://localhost:11434/v1", api_key="ollama", temperature=0.0)`.
  * **Disable Vision:** Set `use_vision=False` to force pure DOM text extraction.
  * **Batch Actions:** Configure `max_actions_per_step=5` so the agent fills multiple fields per inference pass.
  * **Lean Context:** Pass *only* the concise `profile.json` + pre-generated custom answers from ApplyKit.
  * **Hard Safety Guardrail:** The execution loop **MUST STOP before clicking any "Submit", "Apply Now", or final confirmation button**.

---

## 5. Step-by-Step Implementation Plan for Antigravity

Execute the following phases sequentially. Verify each phase with a runnable test before proceeding.

### Phase 1: Environment & Base Repository Setup
1. **Verify Local Services:** Confirm Ollama (`http://localhost:11434`, `OLLAMA_KEEP_ALIVE=5m`), Python 3.12 (`uv`), Bun/Node.js, and Playwright Chromium (`playwright install chromium`).
2. **Clone & Initialize `ApplyKit`:** Clone `https://github.com/wihlarkop/applykit.git` into `./applykit`, point LiteLLM to Ollama, run Alembic migrations, and verify frontend (`localhost:3000`) and backend (`localhost:8000`) boot cleanly.

### Phase 2: Master Profile & Fit-Scoring Rubric Upgrade
1. Create `backend/app/data/master_profile.json` containing the structured candidate data from Section 2.
2. Enhance ApplyKit's Fit Analysis prompt to enforce:
   * **Hard Dealbreaker Checks:** Auto-flag 12/16-month co-ops and defense contractors.
   * **0–100 Fit Score + 1–5 Career-Ops Tier:** Score alignment against embedded/firmware/hardware keywords.
   * **Missing Keyword & Bullet Suggestions:** Structured JSON output for the UI.

### Phase 3: Build the Two-Tier Auto-Apply Service
1. Install `playwright` and `browser-use==1.0.11` (`uv add playwright browser-use==1.0.11`).
2. Create `backend/app/services/auto_apply/` (`ats_detector.py`, `tier1_playwright.py`, `tier2_browser_use.py`, `orchestrator.py`).
3. Expose `POST /api/auto-apply` with live SSE/WebSocket progress streaming.

### Phase 4: Frontend UI Integration (ApplyKit SvelteKit)
1. Add a **"One-Click Auto-Fill (Local Browser)"** button and live **Automation Status Drawer** to the ApplyKit Smart Apply view.
2. Add a **"Mark as Submitted"** button that moves the card to *Applied* on the Kanban board.

### Phase 5: Optional `career-ops` Discovery Bridge
1. Build `scripts/import_career_ops.py` to bulk-import `career-ops` evaluations ($\ge 4/5$) into ApplyKit's SQLite database.

### Phase 6: Full-Loop Autonomous Daemon (Scout $\rightarrow$ Prep $\rightarrow$ Review Queue)
1. **Install Dependencies:** `uv add apscheduler python-jobspy winotify` (use `JobSpy` from GitHub `main` if needed for latest LinkedIn/Indeed fixes).
2. **Build the Background Scout (`backend/app/services/daemon/scout.py`):**
   * Runs on an `APScheduler` background interval (**every 45 minutes with ±10 min randomized jitter** to prevent LinkedIn IP rate-limiting).
   * Queries `JobSpy` (LinkedIn, Indeed, Glassdoor) for `"firmware intern" OR "embedded co-op" OR "hardware intern"` across Ontario (Waterloo, Hamilton, Toronto, Ottawa) and BC (Vancouver), plus polls direct ATS JSON endpoints for Greenhouse/Lever/Ashby and watches AMD/NVIDIA/Tesla career boards.
   * Deduplicates every URL against SQLite (`seen_jobs` table).
3. **Auto-Gatekeeper & Background Drafter (`daemon/worker.py`):**
   * Runs Dealbreaker Filter (rejects defense contractors and 12/16-month terms).
   * Scores remaining jobs with local Ollama. If **Fit Score $\ge 80$**, automatically generates the tailored resume PDF and pre-drafts custom answers, saving the job to status `READY_FOR_REVIEW`.
4. **Live Mode vs. AFK Mode Execution:**
   * **AFK Mode (Default when away/gaming):** Stages all `READY_FOR_REVIEW` jobs in the dashboard queue without opening browser tabs (preventing Workday/iCIMS 15–30 minute session timeouts). When the user clicks **"Start Review Session,"** Tier 1 + Tier 2 executes each job sequentially.
   * **Live Mode (Active at PC):** Automatically opens the next `READY_FOR_REVIEW` job in Chromium, fills it via Tier 1/Tier 2, fires a native **Windows Toast Notification** (`winotify`: *"NVIDIA Firmware Co-op ready for review"*), and pauses. Once the user clicks **Mark as Submitted / Skip** in the UI, the daemon immediately advances to the next queued job.
5. **Dashboard Autopilot Controls:**
   * Add a top-bar **[Start / Stop Autopilot]** toggle, a **Live / AFK Mode** switch, and a live badge showing `Staged for Review (N)`.

### Phase 7: Post-Build `ARCHITECTURE.md` & Interview Readiness Guide
Once all phases are built and verified, **Antigravity MUST generate a concise, scannable `ARCHITECTURE.md` in the project root** so the user can confidently explain and defend the entire system in technical interviews. `ARCHITECTURE.md` must include:
1. **1-Page System Overview & Data Flow:** Plain-English walkthrough of how the SvelteKit UI, FastAPI backend, SQLite DB, APScheduler daemon, Ollama local LLM, and Playwright/`browser-use` CDP session communicate, mapped to the exact key file paths in the repo.
2. **Key Engineering Trade-Offs ("Why We Built It This Way"):**
   * Hybrid Tier 1 Playwright (`<2s`, 0 LLM calls) vs. Tier 2 `browser-use` (`use_vision=False`, batched actions) latency/cost analysis.
   * Local RAG + Structured JSON vs. fine-tuning (avoiding catastrophic forgetting).
   * Local 16 GB VRAM + 32 GB DDR5 RAM MoE offloading (`UD-IQ4_XS` + `OLLAMA_KEEP_ALIVE=5m`) vs. cloud APIs.
   * AFK Pre-Staging vs. Live Mode (mitigating Workday/iCIMS 15–30 min session timeouts).
3. **Two Real Engineering Bugs / Edge Cases Encountered & Fixed:** Document **two concrete technical bugs** actually hit during this build or explicitly engineered around (e.g., iCIMS cross-origin iframe selector isolation, Workday multi-step DOM state/session timeouts, or CDP handoff race conditions between Playwright and `browser-use`), formatted in **Problem $\rightarrow$ Root Cause $\rightarrow$ Fix** structure.
4. **Interview Cheat Sheet (5 Likely Technical Questions + Crisp Answers):** Five realistic systems-design and debugging questions an AI/software/firmware interviewer would ask about this repo, paired with concise, owner-level answers and concrete performance metrics.

---

## 6. Verification & Testing Checklist

Before marking the build complete, Antigravity must verify:
* [ ] **Zero Cloud Calls:** Fit Scoring and Resume Tailoring run 100% on local Ollama (`localhost:11434`).
* [ ] **Tier 1 Speed Test:** Standard fields + PDF upload complete in `< 3 seconds` on Greenhouse/Lever, with verified routing for AMD iCIMS, NVIDIA Workday, and Tesla.
* [ ] **Tier 2 Fallback Test:** `browser-use` answers a custom text-area question using `qwen3:8b` (`use_vision=False`) and **never** clicks Submit.
* [ ] **Dealbreaker Filter Test:** 12-month co-op JDs and defense contractor JDs are automatically flagged/rejected.
* [ ] **Full-Loop Daemon Test:** Toggle Autopilot ON $\rightarrow$ verify Scout deduplicates URLs $\rightarrow$ verify high-scoring job stages in `READY_FOR_REVIEW` $\rightarrow$ verify Windows toast fires in Live Mode $\rightarrow$ verify Ollama unloads VRAM after 5 minutes of idle time.
* [ ] **Documentation Complete:** `ARCHITECTURE.md` is generated in the project root with exact file paths, 2 real Problem $\rightarrow$ Root Cause $\rightarrow$ Fix bug stories, and the 5-question interview cheat sheet.