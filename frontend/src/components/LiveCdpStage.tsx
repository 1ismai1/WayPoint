import type { ReactNode } from "react";
import type { AutoApplyEvent, Job } from "../types";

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
    desc: "Persistent Chromium (:9222) fills standard Workday/iCIMS/ATS fields & uploads PDF in <2s with 0 LLM calls.",
    pct: "35%",
  },
  {
    n: 2,
    num: "02",
    title: "CDP Handoff -> browser-use",
    desc: "Playwright disconnects cleanly; browser-use (qwen3:8b, use_vision=False) answers custom screening questions.",
    pct: "72%",
  },
  {
    n: 3,
    num: "03",
    title: "Hard Guardrail Review Pause",
    desc: "Code-level Submit blocker halts execution before final submit and fires Windows toast for your verification.",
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
  const resumeLabel = job.resume_path || "Firmware_SingleCol_v3.pdf";
  const atsLabel = (job.ats_type || "workday").toUpperCase();
  const jobEvents = events.filter((ev) => ev.job_id === job.id).slice(-4);
  const filledByWaypoint = job.status === "AWAITING_SUBMIT";
  const canMarkManual = ["SCOUTED", "READY_FOR_REVIEW", "NEEDS_HUMAN_AUTH", "SKIPPED", "REJECTED"].includes(
    job.status
  );
  const openPostingLink = (
    <a
      href={job.url}
      target="_blank"
      rel="noopener noreferrer"
      className="inline-block px-3 py-1.5 rounded-[5px] border border-[#086375] text-[#086375] text-xs font-mono hover:bg-[#E8FAF5] transition"
    >
      OPEN POSTING ↗
    </a>
  );

  // Outside demo mode, only show the step-by-step mock while a fill is actually
  // running; otherwise say plainly where this job stands.
  let statusPanel: ReactNode = null;
  if (!demoMode && !isAuth && !simRunning && job.status !== "FILLING") {
    const panels: Record<string, { title: string; tone: string; body: string }> = {
      SKIPPED: {
        title: "SKIPPED · NOT AUTO-FILLED",
        tone: "border-amber-300 bg-amber-50 text-amber-950",
        body:
          job.dealbreaker_reason ||
          "WayPoint can't fill this one. Open the posting and apply there yourself.",
      },
      REJECTED: {
        title: "REJECTED BY THE GRADER",
        tone: "border-red-200 bg-red-50 text-red-900",
        body: job.dealbreaker_reason || "Scored below the bar. You can still apply yourself.",
      },
      SUBMITTED: {
        title: "SUBMITTED ✓",
        tone: "border-[#1DD3B0] bg-[#EEFBF7] text-[#086375]",
        body: "Marked as applied.",
      },
      INTERVIEW: {
        title: "INTERVIEW ✓",
        tone: "border-[#1DD3B0] bg-[#EEFBF7] text-[#086375]",
        body: "In the interview stage.",
      },
      AWAITING_SUBMIT: {
        title: "AUTO-FILL FINISHED · YOUR TURN",
        tone: "border-[#1DD3B0] bg-[#EEFBF7] text-[#086375]",
        body:
          "Check every field in the Chromium window (WayPoint can miss or mis-fill fields), " +
          "submit there yourself, then click Mark Submitted.",
      },
    };
    const p = panels[job.status] || {
      title: "NOT STARTED",
      tone: "border-[#DCE6E8] bg-[#F4F8F8] text-[#3C1642]",
      body: "Click Run Auto-Fill to open this job in Chromium and fill the form.",
    };
    statusPanel = (
      <div className="p-3.5">
        <div className={`p-3 rounded-[6px] border space-y-2 ${p.tone}`}>
          <div className="text-xs font-mono font-semibold">{p.title}</div>
          <p className="text-xs leading-relaxed">{p.body}</p>
          <div className="flex flex-wrap gap-2">
            {openPostingLink}
            {canMarkManual && (
              <button
                type="button"
                onClick={onMarkSubmitted}
                className="px-3 py-1.5 rounded-[5px] bg-[#3C1642] text-[#1DD3B0] text-xs font-mono cursor-pointer hover:bg-[#086375] hover:text-white transition"
              >
                I APPLIED MANUALLY ✓
              </button>
            )}
          </div>
        </div>
      </div>
    );
  }

  if (!demoMode) {
    // Live mode: just the controls, where the job stands, and the real event trace.
    return (
      <div className="rounded-[10px] border border-[#3C1642]/25 bg-white overflow-hidden shadow-focal">
        <div className="px-4 py-2.5 bg-[#3C1642] text-white flex flex-wrap items-center justify-between gap-2">
          <span className="text-xs font-mono mono-eyebrow text-[#1DD3B0]">AUTO-FILL</span>
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={onRunAutoFill}
              disabled={simRunning}
              className="px-3 py-1 rounded-[5px] bg-[#086375] hover:bg-[#1DD3B0] hover:text-[#3C1642] disabled:opacity-70 text-white border border-[#1DD3B0]/60 text-xs font-mono cursor-pointer transition"
            >
              {simRunning ? "RUNNING..." : "RUN AUTO-FILL ->"}
            </button>
            <button
              type="button"
              onClick={onMarkSubmitted}
              className="px-3 py-1 rounded-[5px] bg-[#1DD3B0] hover:bg-white text-[#3C1642] font-semibold text-xs font-mono cursor-pointer transition"
            >
              {filledByWaypoint ? "MARK SUBMITTED" : "I APPLIED MANUALLY"}
            </button>
          </div>
        </div>
        {runError && !simRunning && (
          <div className="m-3.5 mb-0 p-3 rounded-[6px] border border-red-300 bg-red-50 text-red-900 text-xs space-y-2">
            <div className="font-mono font-semibold">COULDN'T START</div>
            <p className="leading-relaxed">{runError}</p>
            <button
              type="button"
              onClick={onRunAutoFill}
              className="px-3 py-1.5 rounded-[5px] bg-[#3C1642] text-[#1DD3B0] font-mono cursor-pointer hover:bg-[#086375] hover:text-white transition"
            >
              TRY AGAIN
            </button>
          </div>
        )}
        {isAuth ? (
          <div className="p-3.5">
            <div className="p-3 rounded-[6px] border border-amber-300 bg-amber-50 text-amber-950 space-y-2">
              <div className="text-xs font-mono font-semibold">YOUR TURN IN CHROMIUM</div>
              <p className="text-xs leading-relaxed">
                Sign in, enter the code, or click Apply until the form shows, then resume.
              </p>
              <div className="flex flex-wrap gap-2">
                <button
                  type="button"
                  onClick={onResumeAuth}
                  className="px-3 py-1.5 rounded-[5px] bg-[#3C1642] text-[#1DD3B0] text-xs font-mono cursor-pointer hover:bg-[#086375] hover:text-white transition"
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
          <div className="p-3.5 text-xs font-mono text-[#086375]">Filling the form in Chromium…</div>
        )}
        {jobEvents.length > 0 && (
          <div className="m-3.5 mt-0 rounded-[6px] bg-[#2A0E2F] p-2.5 space-y-1 text-xs font-mono text-white">
            <div className="text-[#1DD3B0] mono-eyebrow">SSE EXECUTION TRACE</div>
            {jobEvents.map((ev, idx) => (
              <div key={`${ev.timestamp}-${idx}`} className="flex items-start gap-2 text-white/90">
                <span className="text-[#1DD3B0] shrink-0">[{ev.stage}]</span>
                <span className="break-words">{ev.message}</span>
              </div>
            ))}
          </div>
        )}
      </div>
    );
  }

  return (
    <div className="rounded-[10px] border border-[#3C1642]/25 bg-white overflow-hidden shadow-focal">
      <div className="px-4 py-2.5 border-b border-[#2A0E2F] bg-[#3C1642] text-white flex flex-wrap items-center justify-between gap-2 grain-panel">
        <span className="text-xs font-mono mono-eyebrow text-[#1DD3B0]">
          [→] LIVE CDP STAGE · TWO-TIER AUTOMATION
        </span>
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={onRunAutoFill}
            disabled={simRunning}
            className="px-3 py-1 rounded-[5px] bg-[#086375] hover:bg-[#1DD3B0] hover:text-[#3C1642] disabled:opacity-70 text-white border border-[#1DD3B0]/60 text-xs font-mono cursor-pointer transition"
          >
            {simRunning ? "RUNNING CDP..." : "RUN AUTO-FILL ->"}
          </button>
          {demoMode && (
            <button
              type="button"
              onClick={onPreviewAuthPause}
              className="px-2.5 py-1 rounded-[5px] border border-[#54215C] bg-[#2A0E2F] hover:border-[#1DD3B0] text-white/90 text-xs font-mono cursor-pointer transition"
            >
              PREVIEW OTP PAUSE
            </button>
          )}
          <button
            type="button"
            onClick={onMarkSubmitted}
            className="px-3 py-1 rounded-[5px] bg-[#1DD3B0] hover:bg-white text-[#3C1642] font-semibold text-xs font-mono cursor-pointer transition"
          >
            {filledByWaypoint || demoMode ? "MARK SUBMITTED" : "I APPLIED MANUALLY"}
          </button>
        </div>
      </div>

      <div className="grid grid-cols-1 xl:grid-cols-12">
        <div className="xl:col-span-5 p-3 space-y-2 border-b xl:border-b-0 xl:border-r border-[#DCE6E8] bg-white">
          {STEP_ITEMS.map((sb) => {
            const active = !isAuth && stageStep === sb.n;
            return (
              <button
                key={sb.n}
                type="button"
                onClick={() => onSetStageStep(sb.n)}
                className={`w-full text-left p-2.5 rounded-[6px] border transition cursor-pointer ${
                  active
                    ? "bg-[#EEFBF7] border-[#086375]"
                    : "bg-white border-[#DCE6E8] hover:border-[#3C1642]"
                }`}
              >
                <div className="flex items-center gap-2">
                  <span
                    className={`px-1.5 py-0.5 rounded-[4px] font-mono text-xs ${
                      active
                        ? "bg-[#3C1642] text-[#1DD3B0]"
                        : "bg-[#F4F8F8] text-[#3C1642] border border-[#DCE6E8]"
                    }`}
                  >
                    {sb.num}
                  </span>
                  <span className="text-xs font-semibold text-[#3C1642]">{sb.title}</span>
                </div>
                {active && (
                  <>
                    <p className="text-xs text-[#086375] mt-1.5 leading-relaxed">{sb.desc}</p>
                    <div className="w-full h-0.5 bg-[#DCE6E8] mt-2 rounded overflow-hidden">
                      <div className="h-full bg-[#1DD3B0]" style={{ width: sb.pct }} />
                    </div>
                  </>
                )}
              </button>
            );
          })}
        </div>

        <div
          className="xl:col-span-7 p-4 grain-panel space-y-3"
          style={{ background: "linear-gradient(135deg,#3C1642 0%,#086375 100%)" }}
        >
          <div className="rounded-[8px] border border-white/25 bg-white shadow-focal overflow-hidden">
            <div className="px-3 py-2 border-b border-[#DCE6E8] bg-[#F4F8F8] flex items-center justify-between gap-2">
              <div className="flex items-center gap-1.5 shrink-0">
                <span className="w-2.5 h-2.5 rounded-full bg-[#3C1642]/35" />
                <span className="w-2.5 h-2.5 rounded-full bg-[#086375]/45" />
                <span className="w-2.5 h-2.5 rounded-full bg-[#1DD3B0]" />
              </div>
              <div className="px-2 py-0.5 rounded bg-white border border-[#DCE6E8] text-xs font-mono text-[#086375] truncate flex-1 min-w-0">
                {cleanDomain}
              </div>
              <span className="px-1.5 py-0.5 rounded bg-[#3C1642] text-[#1DD3B0] text-xs font-mono shrink-0 flex items-center gap-1">
                <span className="w-1.5 h-1.5 rounded-full bg-[#1DD3B0]" />
                CDP :9222
              </span>
            </div>

            {statusPanel ? (
              statusPanel
            ) : isAuth ? (
              <div className="p-3.5 space-y-3">
                <div className="p-3 rounded-[6px] border border-amber-300 bg-amber-50 text-amber-950 space-y-2">
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-xs font-mono font-semibold">
                      NEEDS_HUMAN_AUTH · EMAIL OTP GATE
                    </span>
                    <span className="text-xs font-mono px-1.5 py-0.5 rounded bg-amber-200/80">
                      PAUSED
                    </span>
                  </div>
                  <p className="text-xs leading-relaxed">
                    {job.company} ({atsLabel}) requested a sign-in or one-time email verification
                    code. Sign in directly inside the open Chromium tab, then resume Tier 1/2.
                  </p>
                  <button
                    type="button"
                    onClick={onResumeAuth}
                    className="px-3 py-1.5 rounded-[5px] bg-[#3C1642] text-[#1DD3B0] text-xs font-mono cursor-pointer hover:bg-[#086375] hover:text-white transition"
                  >
                    RESUME AFTER SIGN-IN -&gt;
                  </button>
                </div>
              </div>
            ) : stageStep === 1 ? (
              <div className="p-3.5 space-y-2.5 text-xs">
                <div className="flex items-center justify-between">
                  <span className="font-mono text-[#086375] font-semibold">
                    STEP 1 OF 4 · MY INFORMATION
                  </span>
                  <span className="px-2 py-0.5 rounded-[4px] bg-[#E8FAF5] border border-[#1DD3B0] font-mono text-[#086375]">
                    TIER 1 · 1.7s · 0 LLM
                  </span>
                </div>
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                  <div className="p-2 rounded-[5px] border-2 border-[#086375] bg-[#F4F8F8]">
                    <div className="text-xs font-mono text-[#086375]">Legal First / Last</div>
                    <div className="font-medium text-[#3C1642]">{candidateName || "Candidate (set in Profile)"}</div>
                  </div>
                  <div className="p-2 rounded-[5px] border border-[#DCE6E8] bg-white">
                    <div className="text-xs font-mono text-[#64748B]">GitHub &amp; Portfolio</div>
                    <div className="font-mono text-[#3C1642] truncate">
                      {githubUrl.replace(/^https?:\/\//, "") || "—"}
                    </div>
                  </div>
                </div>
                <div className="p-2 rounded-[5px] border border-[#1DD3B0] bg-[#EEFBF7] flex items-center justify-between gap-2">
                  <span className="font-mono text-[#086375] truncate">
                    input[type=&quot;file&quot;] -&gt; {resumeLabel}
                  </span>
                  <span className="font-mono text-[#086375] font-semibold shrink-0">UPLOADED</span>
                </div>
              </div>
            ) : stageStep === 2 ? (
              <div className="p-3.5 space-y-2.5 text-xs">
                <div className="flex items-center justify-between">
                  <span className="font-mono text-[#086375] font-semibold">
                    STEP 3 OF 4 · SCREENING QUESTIONS
                  </span>
                  <span className="px-2 py-0.5 rounded-[4px] bg-[#3C1642] text-[#1DD3B0] font-mono">
                    TIER 2 · qwen3:8b
                  </span>
                </div>
                <div className="p-2.5 rounded-[6px] border-2 border-[#1DD3B0] bg-[#EEFBF7] space-y-1">
                  <div className="font-mono text-[#086375]">
                    Playwright disconnected -&gt; CDP :9222 -&gt; browser-use (max_actions=5)
                  </div>
                  <div className="text-[#3C1642] leading-relaxed">
                    {(job.drafted_answers[0] && job.drafted_answers[0].answer) ||
                      "Filled custom application screening fields from local profile.local.json."}
                  </div>
                </div>
              </div>
            ) : (
              <div className="p-3.5 space-y-2.5 text-xs">
                <div className="flex items-center justify-between">
                  <span className="font-mono text-[#086375] font-semibold">
                    FINAL PAGE · REVIEW BEFORE SUBMIT
                  </span>
                  <span className="px-2 py-0.5 rounded-[4px] bg-[#E8FAF5] border border-[#1DD3B0] font-mono text-[#086375]">
                    6 / 6 VERIFIED
                  </span>
                </div>
                <div className="rounded-[6px] border border-[#DCE6E8] divide-y divide-[#DCE6E8] bg-white">
                  <div className="px-2.5 py-1.5 flex justify-between">
                    <span className="text-[#64748B]">Contact &amp; Links</span>
                    <span className="font-mono text-[#086375]">COMPLETE</span>
                  </div>
                  <div className="px-2.5 py-1.5 flex justify-between">
                    <span className="text-[#64748B]">Resume Attachment</span>
                    <span className="font-mono text-[#086375]">VERIFIED PDF</span>
                  </div>
                  <div className="px-2.5 py-1.5 flex justify-between">
                    <span className="text-[#64748B]">Screening Q&amp;A (Tier 2)</span>
                    <span className="font-mono text-[#086375]">FILLED</span>
                  </div>
                </div>
                <div className="p-2.5 rounded-[6px] bg-[#3C1642] text-white flex flex-wrap items-center justify-between gap-2">
                  <span className="font-mono text-[#1DD3B0] font-semibold">
                    HARD GUARDRAIL: SUBMIT BLOCKED
                  </span>
                  <span className="text-xs text-white/85">
                    Verify in Chromium, then click Mark Submitted
                  </span>
                </div>
              </div>
            )}
          </div>

          {jobEvents.length > 0 && (
            <div className="rounded-[6px] border border-white/20 bg-[#2A0E2F]/90 p-2.5 space-y-1 text-xs font-mono text-white">
              <div className="text-[#1DD3B0] mono-eyebrow">SSE EXECUTION TRACE</div>
              {jobEvents.map((ev, idx) => (
                <div key={`${ev.timestamp}-${idx}`} className="flex items-start gap-2 text-white/90">
                  <span className="text-[#1DD3B0] shrink-0">[{ev.stage}]</span>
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
