# WayPoint

**A local-first AI assistant that finds jobs, scores them against your profile, and fills in application forms for you. You always click Submit yourself.**

Everything runs on your own PC: a FastAPI backend, a React UI, local [Ollama](https://ollama.com) models, and your own Chrome window driven over the DevTools protocol. No cloud LLM is required.

![WayPoint screenshot](docs/screenshot.png)
<!-- TODO: add docs/screenshot.png -->

---

## What it does

1. **Scout** – pulls postings from ATS job boards (Greenhouse, Lever, Ashby), company career sites and optional JobSpy searches. LinkedIn/Indeed listings are resolved to the employer's own application page. It also reads new intern/co-op postings from [AIHawk](https://github.com/feder-cr/Jobs_Applier_AI_Agent_AIHawk)'s public job database ([`feder-cr/jobs`](https://huggingface.co/datasets/feder-cr/jobs) on Hugging Face, ~40 sources): only postings from the last 7 days, and only their title/company/location/date columns are read (HTTP range requests, no descriptions), so a scan downloads a few MB. Postings that have closed are rejected before they are graded or filled. Turn the database off with `JOB_DATABASE_ENABLED=false`; the postings' licences vary by source, so don't republish them.
2. **Gatekeeper** – a regex pre-filter (term length, excluded sectors) plus a local LLM that grades each job A–H against your profile and gives it a 0–100 fit score. Low scores are rejected automatically; you can grade jobs yourself and those grades are fed back as examples.
3. **Auto-fill** – opens the posting in your Chrome, clicks through Apply/Next, uploads your resume and fills the form with the tier ladder below.
4. **Review** – the job stops at `AWAITING_SUBMIT`. You check the form and click Submit.

## Tier ladder

Each page is filled by the cheapest tier that can do it, escalating only for what is left:

| Tier | Engine | Handles |
| --- | --- | --- |
| 1 | Playwright rules | Known fields from your profile (name, email, links, education, work authorization, dropdowns, radios), resume upload, multi-step navigation |
| 2 | `qwen3:8b` (Ollama) | Picks answers for leftover fields, validated against the real options |
| 3 | `qwen4:35b-a3b` (Ollama, vision) | Harder pages the 8B model could not finish |
| 4 | Gemini (optional) | Off unless you store a key |
| — | Human | Sign-in, OTP / email codes, CAPTCHA, anything still empty |

## Safety: the human always clicks Submit

- Submit / Apply-final buttons are blocked in code at two levels (Python click guard + an in-page DOM guard) until the tool hands the tab back to you.
- Logins, verification codes and CAPTCHAs are never automated: the job pauses as **Needs You** and waits.
- LLMs only run on `localhost` (non-loopback Ollama URLs are rejected).
- Site passwords live in Windows Credential Manager (`keyring`) and are stripped from LLM prompts and logs.

## Setup (Windows 11)

**Requirements:** Python 3.12 + [uv](https://docs.astral.sh/uv/), Node.js 20+, Google Chrome, Ollama, and a GPU with ~16 GB VRAM for the 35B model (the 8B model alone runs on less).

### 1. Ollama models

```powershell
ollama pull qwen4:35b-a3b   # scoring + Tier 3
ollama pull qwen3:8b        # Tier 2
```

### 2. Config and profile

```powershell
git clone https://github.com/1ismai1/WayPoint.git C:\WayPoint
cd C:\WayPoint
Copy-Item backend\.env.example backend\.env
Copy-Item backend\app\data\profile.example.json backend\app\data\profile.local.json
```

- Edit `profile.local.json` with your own details (or use the Profile panel in the UI).
- Put your resume PDF in `resumes\` and set `default_resume_filename`.
- Optional: clone [career-ops](https://github.com/career-ops-hq/career-ops) into `career-ops\` and copy the seeds from `backend\app\data\career_ops_seed\` into it (`cv.md`, `portals.yml`, `config\profile.yml`).

`backend/.env`, `profile.local.json`, `resumes/*`, the database and `chrome_profile/` are git-ignored.

### 3. Run

```powershell
# Backend (:8000)
cd C:\WayPoint\backend
uv sync --python 3.12
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000

# Frontend (:3000), second window
cd C:\WayPoint\frontend
npm install
npm run dev

# Chrome with WayPoint's own profile and remote debugging
C:\WayPoint\launch_waypoint_chrome.bat
```

Open **http://localhost:3000**. Sign in to job sites once in the WayPoint Chrome window; logins persist in `chrome_profile\`. With no backend running, the UI falls back to a demo mode with sample data.

## Tests

```powershell
cd backend;  uv run pytest            # offline suite (live Ollama tests are skipped)
cd frontend; npm test -- --run
```

## Docs

- [ARCHITECTURE.md](ARCHITECTURE.md) – components, trade-offs, bug stories, known issues
- [docs/superpowers](docs/superpowers) – original design spec and build plan

## Disclaimer

WayPoint is a personal project for automating *your own* job applications. Many job sites and applicant tracking systems restrict automated access in their terms of service. You are responsible for checking and following the terms of every site you use it on, and for every application you submit. Review each form before you click Submit: AI-filled answers can be wrong. No warranty; see [LICENSE](LICENSE).

## License

[MIT](LICENSE)
