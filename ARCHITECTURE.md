# WayPoint Architecture (Post-Build)

WayPoint is a local-first job application pipeline and editorial review workbench. It combines deterministic scraping, a two-stage local `qwen4:35b-a3b` Gatekeeper, fact-checked `career-ops` PDF tailoring, and a two-tier CDP browser engine (`Playwright` -> `browser-use==1.0.9` with `qwen3:8b`) with a hard Submit blocker.

---

## 1. System Overview & Verified Codebase Map

```
  [Scout Sources]                  [Gatekeeper]                  [Tailoring & Fill]                [Human Gate]
  career-ops / ATS JSON /          Stage 1 Regex Prefilter       career-ops Node Bridge            Chromium CDP Tab
  JobSpy / Manual URL       --->   + Stage 2 qwen4:35b-a3b  ---> + Tier 1 Playwright (<3s)    ---> AWAITING_SUBMIT
  (scout.py, jobs.py)              (gatekeeper.py)               + Tier 2 browser-use (qwen3:8b)   -> mark-submitted
         |                                |                              |                                |
         v                                v                              v                                v
  SQLite WAL (jobs) <----------- Fit Rubric + Drafts <-------- SSE Event Bus + MemoryStore ------> applications.md
```

### Verified File Map

| Layer | File Path | Responsibility |
| :--- | :--- | :--- |
| Config | [`backend/app/config.py`](backend/app/config.py) | `Settings` (`ollama_base_url`, `qwen4:35b-a3b`, `qwen3:8b`, `ollama_keep_alive="5m"`, `ollama_num_ctx=12288`, `fit_score_threshold=70`, `cdp_port=9222`) with loopback validator rejecting cloud URLs. |
| Persistence | [`backend/app/db/models.py`](backend/app/db/models.py) | `JobStatus` enum, `VALID_TRANSITIONS` state machine, `Job`, `LearnedAnswer`, `DaemonState`. |
| DB Session | [`backend/app/db/session.py`](backend/app/db/session.py) | `init_db` enabling `PRAGMA journal_mode=WAL`, `PRAGMA busy_timeout=5000`, `PRAGMA foreign_keys=ON`. |
| Stores | [`backend/app/services/profile_store.py`](backend/app/services/profile_store.py) | `CandidateProfile`, `ProfileStore`, `to_llm_context()` secret stripping, `resolve_resume_path()` traversal guard. |
| Memory & Vault | [`backend/app/services/memory_store.py`](backend/app/services/memory_store.py), [`backend/app/services/credential_store.py`](backend/app/services/credential_store.py) | Scope-ranked learned Q&A cache (`tenant_host` > `ats_type` > `*`); OS `keyring` credential storage with write-only password handling. |
| URL & ATS | [`backend/app/services/url_utils.py`](backend/app/services/url_utils.py), [`backend/app/services/ats_detector.py`](backend/app/services/ats_detector.py) | Redirect unwrapping + tracking-param canonicalization; multi-tenant ATS classification (Workday `*.wd*.myworkdayjobs.com`, iCIMS, Tesla, Greenhouse, Lever, Ashby, SmartRecruiters, BambooHR). |
| Local LLM & Gatekeeper | [`backend/app/services/llm_client.py`](backend/app/services/llm_client.py), [`backend/app/services/gatekeeper.py`](backend/app/services/gatekeeper.py) | Loopback `/api/chat` `OllamaClient` (`extract_json_dict`); Stage 1 deterministic rejection (defense contractors, 12/16-month terms) + Stage 2 `qwen4:35b-a3b` Career-Ops A–H rubric & Answer Bank drafting. |
| Career-Ops Bridge | [`backend/app/services/career_ops_bridge.py`](backend/app/services/career_ops_bridge.py) | Async Node subprocess bridge (`scan.mjs`, `verify-cv-facts.mjs`, `generate-pdf.mjs`), strict `_TailorPatch` Pydantic validation, static PDF fallback, and deterministic `applications.md` export. |
| Browser & Guardrails | [`backend/app/services/auto_apply/browser_manager.py`](backend/app/services/auto_apply/browser_manager.py), [`backend/app/services/auto_apply/guardrails.py`](backend/app/services/auto_apply/guardrails.py) | Single-lock persistent Chromium launcher on CDP `:9222` with crash recovery; `is_submit_control()` and `detect_otp_or_captcha()`. |
| Two-Tier Engine | [`backend/app/services/auto_apply/tier1_playwright.py`](backend/app/services/auto_apply/tier1_playwright.py), [`backend/app/services/auto_apply/tier2_browser_use.py`](backend/app/services/auto_apply/tier2_browser_use.py) | Tier 1 deterministic Playwright fill + PDF upload + `capture_user_interventions()` DOM readback; Tier 2 `browser-use==1.0.9` + `qwen3:8b` fallback with `GuardedController` + `_DOM_SUBMIT_GUARD_JS`. |
| Orchestrator | [`backend/app/services/auto_apply/orchestrator.py`](backend/app/services/auto_apply/orchestrator.py) | Coordinates Tier 1 -> CDP handoff -> Tier 2, streams `_redact_payload`-scrubbed SSE events, sends `winotify` Windows toasts. |
| Autopilot Daemon | [`backend/app/services/daemon/scout.py`](backend/app/services/daemon/scout.py), [`backend/app/services/daemon/worker.py`](backend/app/services/daemon/worker.py) | `ScoutService` (career-ops, Greenhouse/Lever/Ashby JSON feeds, opt-in JobSpy); `AutopilotWorker.run_batch_and_dispatch()` / `run_autopilot_cycle()` enforcing VRAM-batched Phase 1 (`qwen4:35b-a3b` scoring & drafting; AFK stops here) before Phase 2 (Live CDP fill; tailored PDFs run on-demand via `/api/jobs/{id}/generate-pdf`). |
| API & App | [`backend/app/main.py`](backend/app/main.py), [`backend/app/api/jobs.py`](backend/app/api/jobs.py), [`backend/app/api/auto_apply.py`](backend/app/api/auto_apply.py), [`backend/app/api/daemon.py`](backend/app/api/daemon.py), [`backend/app/api/profile.py`](backend/app/api/profile.py) | FastAPI lifespan wiring APScheduler (`asyncio.Lock`), REST endpoints, and `/api/auto-apply/events` SSE stream. |
| Frontend | [`frontend/src/App.tsx`](frontend/src/App.tsx), [`frontend/src/api/client.ts`](frontend/src/api/client.ts), [`frontend/src/data/demoData.ts`](frontend/src/data/demoData.ts) | Deep Plum editorial React/Vite workspace (`ReviewQueueView`, `LiveCdpStage`, `KanbanView`, `ScoutRulesView`, `ProfileMemoryModal`, `QuickLinkComposer`, `Sidebar`, `TopBar`) with automatic Demo Mode fallback. |
| E2E Verification | [`backend/tests/test_e2e_verification.py`](backend/tests/test_e2e_verification.py) | Offline full-stack API->CDP->Ledger E2E test + `@pytest.mark.live_local` Ollama & Chromium CDP verification suite. |

---

## 2. Key Engineering Trade-Offs

### Tier 1 Deterministic Playwright vs. Tier 2 `browser-use` (`qwen3:8b`)
- **Choice:** Run deterministic Playwright (`Tier1PlaywrightFiller`) first for every known ATS field, resume `<input type="file">`, and multi-step Workday navigation, and invoke `Tier2BrowserUseRunner` (`browser-use==1.0.9` + `qwen3:8b`) **only** when `remaining_fields` is non-empty or Tier 1 did not reach the Review step.
- **Measured payoff:** On the local Greenhouse mock form, Tier 1 filled 6 standard fields + uploaded the PDF in **688 ms** (`< 3 s` budget), whereas Tier 2 `browser-use` took **11.34 s** (`2 steps`, `10 s` agent loop) with `qwen3:8b` default thinking disabled (`reasoning_effort="none"`), versus **153 s** (`15 steps`) with thinking left enabled. Skipping Tier 2 whenever Tier 1 reaches Review cleanly saves >11 s and avoids LLM variance.

### 16 GB VRAM Batching (`qwen4:35b-a3b` before `qwen3:8b`) & `5m` Keep-Alive
- **Choice:** `AutopilotWorker.run_batch_and_dispatch()`, invoked by `run_autopilot_cycle()` (`backend/app/services/daemon/worker.py`), drains **all** un-scored `SCOUTED` postings through `qwen4:35b-a3b` in Phase 1 before starting **any** `qwen3:8b` CDP browser session in Phase 2, with `OLLAMA_KEEP_ALIVE=5m`.
- **Measured hardware reality:** On an RTX 5060 Ti (16,311 MiB VRAM) + 32 GB DDR5 RAM, `qwen4:35b-a3b` is 36 GB (`63%/37% CPU/GPU` split in `ollama ps` at `num_ctx=12288`, `53.98 s`–`83.17 s` per evaluation), while `qwen3:8b` is 5.6 GB (`100% GPU`, `6,321 MiB` total VRAM used / `9,730 MiB` free). Interleaving both models per job would thrash 36 GB model loads across PCIe/disk on every posting; phase-batching loads `qwen4` once, evaluates the entire queue, then hands the GPU exclusively to `qwen3:8b`.
- **Production `qwen3:8b` thinking-mode fix:** Under `browser-use==1.0.9` (which uses a Pydantic AI Python-REPL agent loop), `qwen3:8b`'s default `thinking=true` template wasted 153 s in `ThinkingPart` tokens, and without a REPL execution hint the 8B model called `finish()` instead of mutating the DOM. `Tier2BrowserUseRunner` (`backend/app/services/auto_apply/tier2_browser_use.py`) passes `reasoning_effort="none"` to `ChatOpenAI` and includes a concise `python` REPL `js(...)` rule in `build_task_prompt()`, cutting Tier 2 execution to **11.34 s** (`2 steps`, verified DOM fill) in unmodified production code.

### `career-ops` + Answer Bank + Fact Verification vs. Fine-Tuning
- **Choice:** Keep candidate proof points, project metrics, and engineering stories in `career-ops/cv.md` and `Gatekeeper`'s Answer Bank (`backend/app/services/gatekeeper.py`), and restrict LLM CV tailoring (`CareerOpsBridge.generate_tailored_pdf`) to a strict `_TailorPatch` JSON schema verified by `verify-cv-facts.mjs` before rendering via `generate-pdf.mjs`.
- **Why:** Fine-tuning a local 35B/8B model does not prevent hallucinated dates, companies, or percentages, and goes stale whenever a new co-op project ships. Deterministic fact-checking with automatic static-PDF fallback guarantees zero fabricated claims while keeping iteration purely data-driven.

### AFK Pre-Staging vs. Live Mode Session Timeout Handling
- **Choice:** Default daemon mode is **AFK** (scouting + Gatekeeper scoring & Answer Bank drafting with zero browser launches; tailored PDF generation runs on-demand via `POST /api/jobs/{id}/generate-pdf`). **Live mode** opens the single shared CDP Chromium instance only when the user is present, pauses immediately in `NEEDS_HUMAN_AUTH` on OTP/CAPTCHA/missing credentials, recovers crashed Chromium via `BrowserManager._ensure_browser()`, and halts in `AWAITING_SUBMIT` so ATS session timeouts never result in blind half-submitted applications.

---

## 3. Real `Problem -> Root Cause -> Fix` Bug Stories

### Story 1: Capture-Phase DOM Submit Guard Blocking Human Clicks + Teardown `AttributeError` (`b517067`, `8465365`)
- **Problem:** After Tier 2 `browser-use` finished filling remaining screening fields on a kept-alive CDP tab (`keep_alive=True`) and transitioned the job to `AWAITING_SUBMIT`, clicking the final Submit button manually in Chromium did nothing, and when CDP attachment failed partway through setup, `AsyncExitStack` teardown crashed with `AttributeError: 'NoneType' object has no attribute 'contexts'`.
- **Root Cause:**
  1. `Tier2BrowserUseRunner.run()` injected `_DOM_SUBMIT_GUARD_JS` via both `ctx.add_init_script(...)` and `install_dom_submit_guard(pg)` using capture-phase `click`/`submit` event listeners. Because Playwright only disconnected (`browser.close()`) while leaving the tab alive for the user, the capture-phase listener remained armed in the page and blocked the human's final Submit click (`b517067`).
  2. During the fix in `b517067`, `pw_browser` was reassigned to `None` in the `except` block after `stack.push_async_callback(_cleanup_pw)` had already been registered, so `_cleanup_pw` dereferenced `pw_browser.contexts` when `pw_browser` was `None` (`8465365`).
- **Fix:**
  1. Added `_REMOVE_DOM_SUBMIT_GUARD_JS` + `remove_dom_submit_guard(page)` in `backend/app/services/auto_apply/tier2_browser_use.py` to set `window.__wpSubmitGuardActive = false`, remove and null out both capture-phase listeners (`window.__wpSubmitGuardClickListener` and `window.__wpSubmitGuardSubmitListener`), and set `window.__wpSubmitGuardInstalled = false` in `_cleanup_pw` across all open pages/frames (`b517067`).
  2. Bound `connected_browser` as a default argument `async def _cleanup_pw(target_browser: Any = connected_browser)` with an explicit `if target_browser is not None:` guard before iterating contexts (`8465365`).

### Story 2: Tailored PDF Path Mismatch Triggering Path-Traversal Rejection (`cbbe513`)
- **Problem:** Generating a tailored resume via `POST /api/jobs/{id}/generate-pdf` or patching `resume_path` via `PATCH /api/jobs/{id}` succeeded on API return, but subsequent `AutoApplyOrchestrator.run_job()` execution failed inside `ProfileStore.resolve_resume_path()` when resolving the job's resume for Tier 1 upload.
- **Root Cause:** `CareerOpsBridge.generate_tailored_pdf()` writes verified PDFs under `career-ops/output/`, and `jobs.py` stored that absolute `career-ops/output/...` string directly into `Job.resume_path`. Meanwhile, `ProfileStore.resolve_resume_path()` enforces that any `Job.resume_path` resolves strictly inside `resumes_dir` (`c:\WayPoint\resumes`) as a path-traversal security boundary, rejecting paths pointing outside `resumes_dir`.
- **Fix:** Added `_sync_pdf_into_resumes_dir()` in [`backend/app/api/jobs.py`](backend/app/api/jobs.py) (commit `cbbe513`). Whenever a tailored PDF passes `verify-cv-facts.mjs` (or an absolute path from `career-ops/output/` is patched onto a job), the backend copies the verified PDF into `resumes/tailored/` and persists the relative POSIX path (`tailored/<filename>.pdf`) into `Job.resume_path`, preserving the `resumes_dir` sandbox invariant.

---

## 4. Technical Interview Q&A (With Measured Local Numbers)

### Q1: How do you guarantee the LLM never submits an application by mistake?
**A:** Submit safety is enforced in code across two independent layers, never by prompt instructions alone. First, `GuardedController` (`backend/app/services/auto_apply/tier2_browser_use.py`) intercepts guarded actions through `assert_click_allowed()` -> `is_submit_control()` (`backend/app/services/auto_apply/guardrails.py`), which regex-matches final submit labels (`submit`, `apply now`, `send application`, `confirm submission`, etc.) and inspects Workday's `bottom-navigation-next-button` combined with the active step title (`Review` / `Summary` -> blocked; `My Information` -> allowed). Second, during Tier 2 execution, `_DOM_SUBMIT_GUARD_JS` attaches capture-phase `click` and `submit` listeners on every page, frame, and newly opened tab (`ctx.on("page")`) so even a raw JS click on `#submit_app` is intercepted (`window.__submitted` stayed `False` in both our offline E2E and live `qwen3:8b` CDP runs) until `_cleanup_pw` tears down the guard for human review in `AWAITING_SUBMIT`.

### Q2: Why run a 36 GB `qwen4:35b-a3b` model and an 8B `qwen3:8b` model on a 16 GB VRAM GPU, and how do you avoid VRAM thrashing?
**A:** A single RTX 5060 Ti (16,311 MiB VRAM) cannot hold both `qwen4:35b-a3b` (`63%/37% CPU/GPU` split at `num_ctx=12288`) and `qwen3:8b` (`5.6 GB`, `100% GPU`, `6,321 MiB` total VRAM used during our live run) simultaneously without spilling/reloading weights. `AutopilotWorker` (`backend/app/services/daemon/worker.py`) strictly separates Phase 1 (evaluate every un-scored `SCOUTED` job with `qwen4:35b-a3b`, measured at `53.98 s`–`83.17 s` per call with `OLLAMA_KEEP_ALIVE=5m`) from Phase 2 (browser automation with `qwen3:8b` at `11.34 s`). That turns N model swaps into 1 swap per autopilot cycle, while Stage 1 deterministic prefiltering (`gatekeeper.py`) rejects defense contractors and 12/16-month terms in milliseconds with zero LLM calls.

### Q3: Why build a two-tier Playwright + `browser-use` engine instead of pure `browser-use`?
**A:** Pure LLM browser agents are too slow and non-deterministic for routine ATS inputs. Our deterministic `Tier1PlaywrightFiller` fills standard fields, selects work-authorization dropdowns, uploads the tailored PDF, and advances multi-step Workday wizards in **688 ms** on our live Greenhouse fixture (with a `< 3 s` budget), and skips Tier 2 completely when it reaches a Workday Review step with zero `remaining_fields`. Tier 2 (`browser-use==1.0.9` + `qwen3:8b`) only runs for novel screening questions (`11.34 s` measured with `reasoning_effort="none"`), and every user edit before `mark-submitted` is captured back into `MemoryStore` (`capture_user_interventions`) so the next application on that ATS tenant resolves deterministically in Tier 1.

### Q4: How do you prevent CV tailoring hallucinations and credential leaks?
**A:** CV tailoring (`CareerOpsBridge.generate_tailored_pdf`) only asks `qwen4:35b-a3b` for a strictly typed `_TailorPatch` JSON object (`project_order`, reordered `highlighted_bullets`, `skills_order`) and runs `career-ops/verify-cv-facts.mjs` to ensure zero invented employers, dates, or numeric claims—falling back to the static PDF in `resumes/` on any mismatch or schema error. For credentials, ATS passwords live in Windows Credential Manager via `keyring`, never appear in `GET /api/credentials`, are stripped by `ProfileStore.to_llm_context()` and `sanitize_for_llm()`, and are replaced with `[REDACTED]` in both `AutoApplyOrchestrator` SSE streams and Windows toast notifications (`_redact_payload`).

### Q5: How did you verify the whole system end-to-end without flaky external ATS portals?
**A:** `backend/tests/test_e2e_verification.py` provides two complementary layers. First, `test_e2e_offline_stage_evaluate_fill_guardrail_submit_and_ledger` runs inside the default `pytest -v` suite (**54 passed, 2 skipped in 43.93 s**) and drives the real FastAPI app, SQLite WAL, URL canonicalization/deduplication, Gatekeeper, local HTTP fixture forms, real Chromium CDP Tier 1 fill, DOM Submit guard probing, `mark-submitted` DOM readback into `MemoryStore`, and `applications.md` export. Second, `pytest -m live_local -v -s` runs against unmodified production code and the real local `Ollama v0.40.21` daemon (`qwen4:35b-a3b` `83.17 s` / `fit_score=95`, `qwen3:8b` Tier 2 `11.34 s` after `688 ms` Tier 1; `14.51 s` total) and real Chromium CDP, plus `ollama ps` / `nvidia-smi` verification (**2 passed in 101.45 s**), alongside Vitest (`7 passed in 4.86 s`) and Vite production build (`869 ms`).
