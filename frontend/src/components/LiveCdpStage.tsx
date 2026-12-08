import type { ReactNode } from "react";
import type { AutoApplyEvent, Job } from "../types";
import { safeExternalUrl } from "../utils/url";

interface LiveCdpStageProps {
  job: Job;
  demoMode: boolean;
  stageStep: 1 | 2 | 3;
  simRunning: boolean;
  authPreview: boolean;
  runError?: string;
  events: AutoApplyEvent[];
  onSetStageStep: (step: 1 | 2 | 3) => void;
  onRunAutoFill: () => void;
  onPreviewAuthPause: () => void;
  onResumeAuth: () => void;
  onMarkSubmitted: () => void;
  candidateName?: string;
  githubUrl?: string;
}

const STEP_ITEMS: Array<{ n: 1 | 2 | 3; num: string; title: string; desc: string; pct: string }> = [
  {
    n: 1,
    num: "01",
    title: "Tier 1 Playwright Fast-Fill",
    desc: "Persistent Chrome (:9222) fills standard Workday/iCIMS/ATS fields & uploads PDF in <2s with 0 LLM calls.",
    pct: "35%",
  },
  {
    n: 2,
    num: "02",
    title: "CDP Handoff -> browser-use",
    desc: "Playwright hands off over CDP; qwen3:8b picks validated answers for novel screening questions.",
    pct: "72%",
  },
  {
    n: 3,
    num: "03",
    title: "Hard Guardrail Review Pause",
    desc: "Code-level Submit blocker halts execution before final submit and notifies you for human review.",
    pct: "100%",
  },
];

export function LiveCdpStage({
  job,
  demoMode,
  stageStep,
  simRunning,
  authPreview,
  runError = "",
  events,
  onSetStageStep,
  onRunAutoFill,
  onPreviewAuthPause,
  onResumeAuth,
  onMarkSubmitted,
  candidateName = "",
  githubUrl = "",
}: LiveCdpStageProps) {
  const isAuth = authPreview || job.status === "NEEDS_HUMAN_AUTH";
  const cleanDomain = job.url.replace(/^https?:\/\//, "").slice(0, 60);
  const resumeLabel = job.resume_path || "Ismail_Ahmed_Resume.pdf";
  const atsLabel = (job.ats_type || "workday").toUpperCase();
  const jobEvents = events.filter((ev) => ev.job_id === job.id).slice(-5);
  const filledByWaypoint = job.status === "AWAITING_SUBMIT";
  const safeUrl = safeExternalUrl(job.url);

  const openPostingLink = (
    <a
      href={safeUrl}
      target="_blank"
      rel="noopener noreferrer"
      className="tactile-btn inline-block px-3 py-1.5 rounded-[var(--wp-r-sm)] border border-[var(--wp-border)] bg-[var(--wp-surface)] text-[var(--wp-ink)] text-xs wp-mono hover:border-[var(--wp-brand)]"
    >
      OPEN POSTING ↗
    </a>
  );

  let statusPanel: ReactNode = null;
  if (!demoMode && !isAuth && !simRunning && job.status !== "FILLING") {
    const panels: Record<string, { title: string; tone: string; body: string }> = {
      SKIPPED: {
        title: "SKIPPED · NOT AUTO-FILLED",
        tone: "border-[var(--wp-warn)]/40 bg-[var(--wp-warn-mist)] text-[var(--wp-ink)]",
        body:
          job.dealbreaker_reason ||
          "WayPoint can't fill this one. Open the posting and apply there yourself.",
      },
      REJECTED: {
        title: "REJECTED BY THE GRADER",
        tone: "border-[var(--wp-danger)]/35 bg-[var(--wp-danger-mist)] text-[var(--wp-danger)]",
        body: job.dealbreaker_reason || "Scored below the bar. You can still apply yourself.",
      },
      SUBMITTED: {
        title: "SUBMITTED ✓",
        tone: "border-[var(--wp-done)]/40 bg-[var(--wp-done-mist)] text-[var(--wp-done)]",
        body: "Marked as applied.",
      },
      INTERVIEW: {
        title: "INTERVIEW ✓",
        tone: "border-[var(--wp-done)]/40 bg-[var(--wp-done-mist)] text-[var(--wp-done)]",
        body: "In the interview stage.",
      },
      AWAITING_SUBMIT: {
        title: "AUTO-FILL FINISHED · YOUR TURN",
        tone: "border-[var(--wp-done)]/40 bg-[var(--wp-done-mist)] text-[var(--wp-ink)]",
        body:
          "Check every field in the Chrome window (WayPoint can miss or mis-fill fields), " +
          "submit there yourself, then click Mark Submitted. Page still empty or you moved " +
          "to a new step? Click Continue Filling.",
      },
    };
    const p = panels[job.status] || {
      title: "NOT STARTED",
      tone: "border-[var(--wp-border)] bg-[var(--wp-canvas)] text-[var(--wp-ink)]",
      body: "Click Run Auto-Fill to open this job in Chrome and fill the form.",
    };
    statusPanel = (
      <div className="p-3.5">
        <div className={`p-3.5 rounded-[var(--wp-r-md)] border space-y-2 ${p.tone}`}>
          <div className="text-xs wp-mono font-semibold">{p.title}</div>
          <p className="text-xs leading-relaxed">{p.body}</p>
          <div className="flex flex-wrap gap-2">{openPostingLink}</div>
        </div>
      </div>
    );
  }

  if (!demoMode) {
    return (
      <div className="rounded-[var(--wp-r-lg)] border border-[var(--wp-border)] bg-[var(--wp-surface)] overflow-hidden shadow-card">
        <div className="px-4 py-2.5 bg-[var(--wp-stone)] border-b border-[var(--wp-border)] flex flex-wrap items-center justify-between gap-2">
          <span className="text-xs wp-mono mono-eyebrow font-semibold text-[var(--wp-ink)]">
            AUTO-FILL STAGE · LIVE CHROME CDP
          </span>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={onRunAutoFill}
              disabled={simRunning}
              className="tactile-btn px-3 py-1.5 rounded-[var(--wp-r-sm)] bg-[var(--wp-brand)] hover:bg-[var(--wp-brand-deep)] disabled:opacity-60 text-white text-xs wp-mono font-semibold cursor-pointer"
            >
              {simRunning ? "RUNNING..." : "RUN AUTO-FILL ->"}
            </button>
            {(job.status === "AWAITING_SUBMIT" || job.status === "NEEDS_HUMAN_AUTH") && (
              <button
                type="button"
                onClick={onResumeAuth}
                disabled={simRunning}
                title="Keep filling the page that's open in Chrome now (e.g. after you signed in)"
                className="tactile-btn px-3 py-1.5 rounded-[var(--wp-r-sm)] border border-[var(--wp-brand)] text-[var(--wp-brand)] hover:bg-[var(--wp-brand)] hover:text-white disabled:opacity-60 text-xs wp-mono font-semibold cursor-pointer"
              >
                CONTINUE FILLING ↻
              </button>
            )}
            <button
              type="button"
              onClick={onMarkSubmitted}
              className="tactile-btn px-3 py-1.5 rounded-[var(--wp-r-sm)] bg-[var(--wp-done)] hover:opacity-90 text-white font-semibold text-xs wp-mono cursor-pointer"
            >
              {filledByWaypoint ? "MARK SUBMITTED" : "I APPLIED MANUALLY"}
            </button>
          </div>
        </div>

        {runError && !simRunning && (
          <div className="m-3.5 mb-0 p-3 rounded-[var(--wp-r-md)] border border-[var(--wp-danger)]/40 bg-[var(--wp-danger-mist)] text-[var(--wp-danger)] text-xs space-y-2">
            <div className="wp-mono font-semibold">COULDN'T START</div>
            <p className="leading-relaxed">{runError}</p>
            <button
              type="button"
              onClick={onRunAutoFill}
              className="tactile-btn px-3 py-1.5 rounded-[var(--wp-r-sm)] bg-[var(--wp-brand)] text-white wp-mono cursor-pointer"
            >
              TRY AGAIN
            </button>
          </div>
        )}

        {isAuth ? (
          <div className="p-3.5">
            <div className="p-3.5 rounded-[var(--wp-r-md)] border border-[var(--wp-warn)]/40 bg-[var(--wp-warn-mist)] text-[var(--wp-ink)] space-y-2">
              <div className="text-xs wp-mono font-semibold text-[var(--wp-warn)]">
                YOUR TURN IN CHROME
              </div>
              <p className="text-xs leading-relaxed text-[var(--wp-smoke)]">
                Sign in, enter the code, or click Apply until the form shows, then resume.
              </p>
              <div className="flex flex-wrap gap-2">
                <button
                  type="button"
                  onClick={onResumeAuth}
                  className="tactile-btn px-3 py-1.5 rounded-[var(--wp-r-sm)] bg-[var(--wp-brand)] hover:bg-[var(--wp-brand-deep)] text-white text-xs wp-mono font-semibold cursor-pointer"
                >
                  RESUME -&gt;
                </button>
                {openPostingLink}
              </div>
            </div>
          </div>
        ) : statusPanel ? (
          statusPanel
        ) : (
          <div className="p-3.5 text-xs wp-mono text-[var(--wp-brand)] flex items-center gap-2">
            <span className="w-2 h-2 rounded-full bg-[var(--wp-brand)] live-dot" />
            Filling the form in Chrome…
          </div>
        )}

        {jobEvents.length > 0 && (
          <div className="m-3.5 mt-0 rounded-[var(--wp-r-md)] border border-[var(--wp-border)] bg-[var(--wp-canvas)] p-3 space-y-1.5 text-xs wp-mono">
            <div className="text-[var(--wp-muted)] mono-eyebrow font-semibold">
              SSE EXECUTION TRACE
            </div>
            {jobEvents.map((ev, idx) => (
              <div key={`${ev.timestamp}-${idx}`} className="flex items-start gap-2">
                <span className="text-[var(--wp-brand)] font-semibold shrink-0">
                  [{ev.stage}]
                </span>
                <span className="text-[var(--wp-ink)] break-words">{ev.message}</span>
              </div>
            ))}
          </div>
        )}
      </div>
    );
  }

  return (
    <div className="rounded-[var(--wp-r-lg)] border border-[var(--wp-border)] bg-[var(--wp-surface)] overflow-hidden shadow-card">
      <div className="px-4 py-2.5 border-b border-[var(--wp-border)] bg-[var(--wp-stone)] flex flex-wrap items-center justify-between gap-2">
        <span className="text-xs wp-mono mono-eyebrow font-semibold text-[var(--wp-ink)]">
          [→] LIVE CDP STAGE · TWO-TIER AUTOMATION
        </span>
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={onRunAutoFill}
            disabled={simRunning}
            className="tactile-btn px-3 py-1.5 rounded-[var(--wp-r-sm)] bg-[var(--wp-brand)] hover:bg-[var(--wp-brand-deep)] disabled:opacity-60 text-white text-xs wp-mono font-semibold cursor-pointer"
          >
            {simRunning ? "RUNNING CDP..." : "RUN AUTO-FILL ->"}
          </button>
          <button
            type="button"
            onClick={onPreviewAuthPause}
            className="tactile-btn px-2.5 py-1.5 rounded-[var(--wp-r-sm)] border border-[var(--wp-border)] bg-[var(--wp-surface)] hover:border-[var(--wp-brand)] text-[var(--wp-ink)] text-xs wp-mono cursor-pointer"
          >
            PREVIEW OTP PAUSE
          </button>
          <button
            type="button"
            onClick={onMarkSubmitted}
            className="tactile-btn px-3 py-1.5 rounded-[var(--wp-r-sm)] bg-[var(--wp-done)] hover:opacity-90 text-white font-semibold text-xs wp-mono cursor-pointer"
          >
            MARK SUBMITTED
          </button>
        </div>
      </div>

      <div className="grid grid-cols-1 xl:grid-cols-12">
        <div className="xl:col-span-5 p-3 space-y-2 border-b xl:border-b-0 xl:border-r border-[var(--wp-border)] bg-[var(--wp-surface)]">
          {STEP_ITEMS.map((sb) => {
            const active = !isAuth && stageStep === sb.n;
            return (
              <button
                key={sb.n}
                type="button"
                onClick={() => onSetStageStep(sb.n)}
                className={`tactile-btn w-full text-left p-2.5 rounded-[var(--wp-r-md)] border cursor-pointer ${
                  active
                    ? "bg-[var(--wp-canvas)] border-[var(--wp-brand)]"
                    : "bg-[var(--wp-surface)] border-[var(--wp-border)] hover:border-[var(--wp-border-strong)]"
                }`}
              >
                <div className="flex items-center gap-2">
                  <span
                    className={`px-1.5 py-0.5 rounded-full wp-mono text-xs font-semibold ${
                      active
                        ? "bg-[var(--wp-brand)] text-white"
                        : "bg-[var(--wp-stone)] text-[var(--wp-muted)]"
                    }`}
                  >
                    {sb.num}
                  </span>
                  <span className="text-xs font-semibold text-[var(--wp-ink)]">{sb.title}</span>
                </div>
                {active && (
                  <>
                    <p className="text-xs text-[var(--wp-smoke)] mt-1.5 leading-relaxed">
                      {sb.desc}
                    </p>
                    <div className="w-full h-1 bg-[var(--wp-stone)] mt-2 rounded-full overflow-hidden">
                      <div
                        className="h-full bg-[var(--wp-brand)]"
                        style={{ width: sb.pct }}
                      />
                    </div>
                  </>
                )}
              </button>
            );
          })}
        </div>

        <div className="xl:col-span-7 p-4 hero-wash space-y-3">
          <div className="rounded-[var(--wp-r-lg)] border border-[#E0D9D0] bg-white text-[#211A16] shadow-lg overflow-hidden">
            <div className="px-3 py-2 border-b border-[#E0D9D0] bg-[#FAF7F2] flex items-center justify-between gap-2">
              <div className="flex items-center gap-1.5 shrink-0">
                <span className="w-2.5 h-2.5 rounded-full bg-[#211A16]/25" />
                <span className="w-2.5 h-2.5 rounded-full bg-[var(--wp-brand)] opacity-60" />
                <span className="w-2.5 h-2.5 rounded-full bg-[#14635C]" />
              </div>
              <div className="px-2 py-0.5 rounded bg-white border border-[#E0D9D0] text-xs wp-mono text-[#5D534B] truncate flex-1 min-w-0">
                {cleanDomain}
              </div>
              <span className="px-2 py-0.5 rounded bg-[#E6F3F1] text-[#14635C] text-xs wp-mono font-semibold shrink-0 flex items-center gap-1">
                <span className="w-1.5 h-1.5 rounded-full bg-[#14635C]" />
                CDP :9222
              </span>
            </div>

            {isAuth ? (
              <div className="p-3.5 space-y-3">
                <div className="p-3 rounded-[var(--wp-r-md)] border border-[#C47D1A]/40 bg-[#FCF2E1] text-[#211A16] space-y-2">
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-xs wp-mono font-semibold text-[#C47D1A]">
                      NEEDS_HUMAN_AUTH · EMAIL OTP GATE
                    </span>
                    <span className="text-xs wp-mono px-1.5 py-0.5 rounded bg-white border border-[#E0D9D0]">
                      PAUSED
                    </span>
                  </div>
                  <p className="text-xs leading-relaxed text-[#5D534B]">
                    {job.company} ({atsLabel}) requested a sign-in or one-time email verification
                    code. Sign in directly inside the open Chrome tab, then resume Tier 1/2.
                  </p>
                  <button
                    type="button"
                    onClick={onResumeAuth}
                    className="tactile-btn px-3 py-1.5 rounded-[var(--wp-r-sm)] bg-[var(--wp-brand)] text-white text-xs wp-mono font-semibold cursor-pointer hover:bg-[var(--wp-brand-deep)]"
                  >
                    RESUME AFTER SIGN-IN -&gt;
                  </button>
                </div>
              </div>
            ) : stageStep === 1 ? (
              <div className="p-3.5 space-y-2.5 text-xs">
                <div className="flex items-center justify-between">
                  <span className="wp-mono text-[var(--wp-brand)] font-semibold">
                    STEP 1 OF 4 · MY INFORMATION
                  </span>
                  <span className="px-2 py-0.5 rounded-full bg-[#E6F3F1] wp-mono text-[#14635C] font-semibold">
                    TIER 1 · 1.7s · 0 LLM
                  </span>
                </div>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                  <div className="p-2 rounded-[var(--wp-r-sm)] border border-[#E0D9D0] bg-[#FAF7F2]">
                    <div className="text-xs wp-mono text-[#7E7368]">Legal First / Last</div>
                    <div className="font-semibold text-[#211A16]">
                      {candidateName || "Candidate (set in Profile)"}
                    </div>
                  </div>
                  <div className="p-2 rounded-[var(--wp-r-sm)] border border-[#E0D9D0] bg-white">
                    <div className="text-xs wp-mono text-[#7E7368]">GitHub &amp; Portfolio</div>
                    <div className="wp-mono text-[#211A16] truncate">
                      {githubUrl.replace(/^https?:\/\//, "") || "—"}
                    </div>
                  </div>
                </div>
                <div className="p-2 rounded-[var(--wp-r-sm)] border border-[#14635C]/30 bg-[#E6F3F1] flex items-center justify-between gap-2">
                  <span className="wp-mono text-[#14635C] truncate">
                    input[type=&quot;file&quot;] -&gt; {resumeLabel}
                  </span>
                  <span className="wp-mono text-[#14635C] font-semibold shrink-0">UPLOADED</span>
                </div>
              </div>
            ) : stageStep === 2 ? (
              <div className="p-3.5 space-y-2.5 text-xs">
                <div className="flex items-center justify-between">
                  <span className="wp-mono text-[var(--wp-brand)] font-semibold">
                    STEP 3 OF 4 · SCREENING QUESTIONS
                  </span>
                  <span className="px-2 py-0.5 rounded-full bg-[var(--wp-brand-mist)] text-[var(--wp-brand)] wp-mono font-semibold">
                    TIER 2 · qwen3:8b
                  </span>
                </div>
                <div className="p-2.5 rounded-[var(--wp-r-sm)] border border-[#E0D9D0] bg-[#FAF7F2] space-y-1">
                  <div className="wp-mono text-[#14635C] font-semibold">
                    Playwright disconnected -&gt; CDP :9222 -&gt; browser-use (max_actions=5)
                  </div>
                  <div className="text-[#211A16] leading-relaxed">
                    {(job.drafted_answers[0] && job.drafted_answers[0].answer) ||
                      "Filled custom application screening fields from local profile.local.json."}
                  </div>
                </div>
              </div>
            ) : (
              <div className="p-3.5 space-y-2.5 text-xs">
                <div className="flex items-center justify-between">
                  <span className="wp-mono text-[var(--wp-brand)] font-semibold">
                    FINAL PAGE · REVIEW BEFORE SUBMIT
                  </span>
                  <span className="px-2 py-0.5 rounded-full bg-[#E6F3F1] wp-mono text-[#14635C] font-semibold">
                    6 / 6 VERIFIED
                  </span>
                </div>
                <div className="rounded-[var(--wp-r-sm)] border border-[#E0D9D0] divide-y divide-[#E0D9D0] bg-white">
                  <div className="px-2.5 py-1.5 flex justify-between">
                    <span className="text-[#5D534B]">Contact &amp; Links</span>
                    <span className="wp-mono text-[#14635C] font-semibold">COMPLETE</span>
                  </div>
                  <div className="px-2.5 py-1.5 flex justify-between">
                    <span className="text-[#5D534B]">Resume Attachment</span>
                    <span className="wp-mono text-[#14635C] font-semibold">VERIFIED PDF</span>
                  </div>
                  <div className="px-2.5 py-1.5 flex justify-between">
                    <span className="text-[#5D534B]">Screening Q&amp;A (Tier 2)</span>
                    <span className="wp-mono text-[#14635C] font-semibold">FILLED</span>
                  </div>
                </div>
                <div className="p-2.5 rounded-[var(--wp-r-sm)] bg-[var(--wp-brand-mist)] border border-[#8A1862]/25 text-[#211A16] flex flex-wrap items-center justify-between gap-2">
                  <span className="wp-mono text-[var(--wp-brand)] font-semibold">
                    HARD GUARDRAIL: SUBMIT BLOCKED
                  </span>
                  <span className="text-xs text-[#5D534B]">
                    Verify in Chrome, then click Mark Submitted
                  </span>
                </div>
              </div>
            )}
          </div>

          {jobEvents.length > 0 && (
            <div className="rounded-[var(--wp-r-md)] border border-white/25 bg-[#211A16]/85 p-2.5 space-y-1 text-xs wp-mono text-white">
              <div className="text-white/75 mono-eyebrow">SSE EXECUTION TRACE</div>
              {jobEvents.map((ev, idx) => (
                <div key={`${ev.timestamp}-${idx}`} className="flex items-start gap-2 text-white/95">
                  <span className="text-[#D8B4FE] shrink-0">[{ev.stage}]</span>
                  <span className="break-words">{ev.message}</span>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
